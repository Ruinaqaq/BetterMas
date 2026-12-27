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
# 随插件内置的透明底兜底图标（公开源暂未收录的物品，文件名即图标资源 ID）
_BUILTIN_ICON_DIR = Path(__file__).with_name("builtin_icons")
_MAP_LOCK = threading.Lock()
_MAP: dict[str, str] | None = None
_ABORT = threading.Event()
# 批量下载时的总时限，超时后剩余材料先用文字占位，下次读取再补
_PREFETCH_BUDGET_SECONDS = 30.0
_MISSING_TTL_SECONDS = 7 * 24 * 3600
# 增加新图标源或收紧图标校验后递增，旧的 missing 标记自动失效，便于补回之前 404 的图标
_MISSING_MARKER_VERSION = 5
_TRADITIONAL_SWAP = str.maketrans("毀橫殘師", "毁横残师")
# 识别脚本 / OCR 常见误识别名 → 游戏内真实材料名（BetterGI 会把挪德卡莱生物「月萤虫」识成「萤火虫」）
_OCR_NAME_ALIASES: dict[str, str] = {
    "萤火虫": "月萤虫",
}
# BWIKI 原神分站的上传文件里有一批「无背景-分类-物品名.png」透明底物品图（256×256 RGBA），
# 比物品页面首图（220×220 不透明卡面图）更适合作为统一的物品图标。
_NOBG_PREFIX = "无背景"
_NOBG_INDEX_FILE = "ys-nobg-index.json"
_NOBG_INDEX_TTL = 3 * 24 * 3600
_NOBG_FAIL_COOLDOWN = 300.0
_NOBG_LOCK = threading.Lock()
_NOBG_MEM: dict[str, dict[str, str]] = {}
_NOBG_FAILED_AT: dict[str, float] = {}
# 原神图标要求透明底：解码结果按 (路径, mtime_ns, size) 缓存，避免重复解码
_ALPHA_CACHE: dict[tuple[str, int, int], bool] = {}
_ALPHA_CACHE_LOCK = threading.Lock()
_MIN_ICON_TRANSPARENT_RATIO = 0.05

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
    "okww": "wutheringwaves",
    "wxnn": "wxnn",
    "无限暖暖": "wxnn",
    "infinitynikki": "wxnn",
    "奇想盒": "wxnn",
    "whimbox": "wxnn",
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
    "yh": "yh",
    "异环": "yh",
    "oknte": "yh",
    "ok-nte": "yh",
    "neverness": "yh",
    "ap": "ap",
    "蓝色星原": "ap",
    "蓝色星原：旅谣": "ap",
    "蓝色星原:旅谣": "ap",
    "azurpromilia": "ap",
    "promilia": "ap",
    "okap": "ap",
    "ok-ap": "ap",
    "limbuscompany": "limbuscompany",
    "limbus": "limbuscompany",
    "边狱公司": "limbuscompany",
    "边狱巴士": "limbuscompany",
    "aalc": "limbuscompany",
}
_GAME_WIKI_ITEMS = tuple(
    sorted(_GAME_WIKIS.items(), key=lambda item: -len(item[0]))
)
# 纯 ASCII 别名按词边界匹配，避免 ap / yh / ys / sr / ba 等短别名误命中 snap / analysis 等单词
_GAME_WIKI_ASCII_PATTERNS = {
    alias: re.compile(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])")
    for alias, _ in _GAME_WIKI_ITEMS
    if alias.isascii()
}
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
    "wxnn",
    "yh",
    "ap",
    "limbuscompany",
)
# 部分游戏没有独立物品词条，图标集中在图鉴/筛选列表页：slug → (页面标题, 解析方式)
_BWIKI_LIST_PAGES: dict[str, tuple[str, str]] = {
    "wxnn": ("道具图鉴", "wxnn"),
    "ap": ("物品一览", "ap"),
    "stellasora": ("道具筛选", "stellasora"),
}
# 异环等 BWIKI 尚在建设中的分站改用第三方图鉴站（静态 HTML 列表）
_MYSQIL_DATABASE_URL = "https://wiki.mysqil.com/database"
_MYSQIL_REFERER = "https://wiki.mysqil.com/"
# 星穹铁道优先用 StarRailRes 的中文物品索引 + 透明底官方图标（BWIKI 物品页是带底卡面图）。
# raw.githubusercontent 在部分网络下不稳定，按 CDN 镜像顺序回退。
_STARRAIL_INDEX_URLS = (
    "https://testingcf.jsdelivr.net/gh/Mar-7th/StarRailRes@master/index_min/cn/items.json",
    "https://gcore.jsdelivr.net/gh/Mar-7th/StarRailRes@master/index_new/cn/items.json",
    "https://raw.githubusercontent.com/Mar-7th/StarRailRes/master/index_new/cn/items.json",
)
_STARRAIL_ASSET_BASES = (
    "https://gcore.jsdelivr.net/gh/Mar-7th/StarRailRes@master/",
    "https://testingcf.jsdelivr.net/gh/Mar-7th/StarRailRes@master/",
    "https://raw.githubusercontent.com/Mar-7th/StarRailRes/master/",
)
_STARRAIL_ASSET_BASE = _STARRAIL_ASSET_BASES[0]
# 蔚蓝档案 BWIKI 没有物品词条：用 SchaleDB 中文货币表 + 官方透明底图标（信用点在表里叫「信用积分」）
_SCHALE_CURRENCY_URL = "https://schaledb.com/data/cn/currency.json"
_SCHALE_ASSET_BASE = "https://schaledb.com/"
_SCHALE_REFERER = "https://schaledb.com/"
_BA_CURRENCY_ALIASES = {"信用点": "信用积分"}
# 终末地：BWIKI 物品页缺大量新道具，改用终末地 Wiki（fz.wiki）公开物品索引（1337+ 条）
# 外加两条不在物品索引里的奖励型道具（行动资历、通行证经验）
_FZ_ZMD_ITEMS_URL = (
    "https://api.fz.wiki/api/v1/articles/by-title?ns=0&title=%E7%89%A9%E5%93%81"
    "&withRevision=1"
)
_FZ_REFERER = "https://www.fz.wiki/"
_ZMD_FZ_EXTRA_ICONS = {
    "行动资历": "https://assets.fz.wiki/c3338b6b5f3d4283/80b95cce686f8179.png",
    "通行证经验": "https://assets.fz.wiki/c3338b6b5f3d4283/74516bdf300be13a.png",
}
_WIKI_INDEX_SLUGS = ("sr", "ba", "zmd", *_BWIKI_LIST_PAGES.keys(), "yh")
# 这些分站只接受透明底图标（避免写入带底卡面图）
_INDEX_REQUIRE_TRANSPARENT_SLUGS = frozenset({"sr", "ba", "zmd"})
_WIKI_INDEX_TTL = 3 * 24 * 3600
_WIKI_INDEX_FAIL_COOLDOWN = 300.0
_WIKI_INDEX_LOCK = threading.Lock()
_WIKI_INDEX_MEM: dict[str, dict[str, str]] = {}
_WIKI_INDEX_FAILED_AT: dict[str, float] = {}
_MYSQIL_ITEM_RE = re.compile(
    r'data-name="(?P<name>[^"]+)"[^>]*>.*?<img[^>]*\bsrc="(?P<src>[^"]+)"',
    re.S,
)
_COMMON_ITEM_NAME_RE = re.compile(r'<span class="common_item-name">(?P<name>[^<]+)</span>')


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
    alias = _OCR_NAME_ALIASES.get(key)
    if alias:
        icon = mapping.get(alias)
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
        pattern = _GAME_WIKI_ASCII_PATTERNS.get(alias)
        if pattern is not None:
            if pattern.search(text):
                return slug
        elif alias in text:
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


def _image_transparency_ok(source: Any) -> bool:
    """判断原图是否为「透明底图标」：至少有 5% 采样像素是透明/半透明。

    BWIKI 物品页面首图是带稀有度底色的 220×220 不透明卡面图，和透明底物品图标混用会显得
    图标类型不统一，因此要求透明底图标的分站只接受透明底图片。``source`` 可以是路径或文件对象。
    """
    try:
        from PIL import Image  # type: ignore

        with Image.open(source) as image:
            rgba = image.convert("RGBA")
            samples = list(rgba.resize((32, 32)).getdata())
        if not samples:
            return False
        transparent = sum(1 for pixel in samples if pixel[3] < 16)
        return (transparent / len(samples)) >= _MIN_ICON_TRANSPARENT_RATIO
    except Exception:
        return False


def _png_color_type(path: Path) -> int | None:
    """只读 PNG 头部 26 字节拿到颜色类型；RGB(2) 一定不透明，可快速判否。"""
    try:
        with path.open("rb") as handle:
            header = handle.read(26)
    except OSError:
        return None
    if len(header) < 26 or not header.startswith(b"\x89PNG"):
        return None
    if header[12:16] != b"IHDR":
        return None
    return header[25]


def _icon_file_transparent(path: Path) -> bool:
    try:
        stat = path.stat()
    except OSError:
        return False
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    with _ALPHA_CACHE_LOCK:
        cached = _ALPHA_CACHE.get(key)
    if cached is not None:
        return cached
    color_type = _png_color_type(path)
    if color_type == 2:
        result = False
    else:
        result = _image_transparency_ok(path)
    with _ALPHA_CACHE_LOCK:
        if len(_ALPHA_CACHE) > 4000:
            _ALPHA_CACHE.clear()
        _ALPHA_CACHE[key] = result
    return result


def _valid_icon_file(path: Path | None, *, transparent: bool = False) -> bool:
    if path is None:
        return False
    try:
        if not path.is_file() or path.stat().st_size <= 64:
            return False
    except OSError:
        return False
    if transparent:
        return _icon_file_transparent(path)
    return True


def _valid_icon_for_wiki(path: Path | None, slug: str) -> bool:
    # 原神（ys）与 sr / ba / zmd 统一要求透明底；旧版本缓存的不透明卡面图读取时也会被拒绝并重新抓取
    return _valid_icon_file(
        path,
        transparent=(slug == "ys" or slug in _INDEX_REQUIRE_TRANSPARENT_SLUGS),
    )


def _builtin_icon_path(icon_id: str) -> Path | None:
    key = str(icon_id or "").strip()
    if not key or any(token in key for token in ("/", "\\", "..")):
        return None
    path = _BUILTIN_ICON_DIR / f"{key}.png"
    try:
        return path if path.is_file() else None
    except OSError:
        return None


def icon_path(
    data_dir: str | os.PathLike[str], name: str, *, wiki: str = ""
) -> Path | None:
    slug = _wiki_slug(wiki)
    if slug in ("", "ys"):
        icon_id = icon_id_for(name)
        if icon_id:
            raw = _icons_root(data_dir) / f"{icon_id}.png"
            if _valid_icon_file(raw, transparent=True):
                return raw
            builtin = _builtin_icon_path(icon_id)
            return builtin if _valid_icon_file(builtin, transparent=True) else None
    if slug:
        path = _wiki_icon_path(data_dir, name, slug)
        return path if _valid_icon_for_wiki(path, slug) else None
    for candidate in _FALLBACK_WIKIS:
        path = _wiki_icon_path(data_dir, name, candidate)
        if _valid_icon_for_wiki(path, candidate):
            return path
    return None


def thumb_path(
    data_dir: str | os.PathLike[str], name: str, *, wiki: str = ""
) -> Path | None:
    slug = _wiki_slug(wiki)
    if slug in ("", "ys"):
        icon_id = icon_id_for(name)
        if icon_id:
            raw = _icons_root(data_dir) / f"{icon_id}.png"
            builtin = _builtin_icon_path(icon_id)
            if _valid_icon_file(raw, transparent=True) or _valid_icon_file(builtin, transparent=True):
                return _icons_root(data_dir) / "thumb" / f"{icon_id}.webp"
    if slug:
        raw = _wiki_icon_path(data_dir, name, slug)
        if _valid_icon_for_wiki(raw, slug):
            return _wiki_thumb_path(data_dir, name, slug)
        return None
    for candidate in _FALLBACK_WIKIS:
        if _valid_icon_for_wiki(_wiki_icon_path(data_dir, name, candidate), candidate):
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
    for attempt in range(3):
        try:
            request = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read(4 * 1024 * 1024).decode("utf-8", "replace"), "ok"
        except urllib.error.HTTPError as exc:
            if exc.code in (403, 404, 410):
                return "", "missing"
            if exc.code in (429, 567) and attempt < 2:
                time.sleep(1.0 + attempt * 1.5)
                continue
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


def _store_icon(target: Path, data: bytes, *, require_transparent: bool = False) -> str:
    """校验并写入图标缓存（WebP 自动转换为 PNG），返回 ok / missing / error。"""
    is_png = data.startswith(b"\x89PNG")
    is_webp = data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    if len(data) < 64 or not (is_png or is_webp):
        return "missing"
    if require_transparent and not _image_transparency_ok(io.BytesIO(data)):
        # 不透明卡面图（如 BWIKI 物品页面首图）不写入缓存，避免污染物品图标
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
    target: Path,
    url: str,
    *,
    timeout: float,
    referer: str = "",
    require_transparent: bool = False,
) -> str:
    headers = {"User-Agent": _USER_AGENT}
    if referer:
        headers["Referer"] = referer
    for attempt in range(3):
        try:
            request = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(request, timeout=timeout) as response:
                data = response.read(4 * 1024 * 1024)
            return _store_icon(target, data, require_transparent=require_transparent)
        except urllib.error.HTTPError as exc:
            if exc.code in (403, 404, 410):
                return "missing"
            if exc.code in (429, 567) and attempt < 2:
                # BWIKI 对高频请求会返回 567 / 429，退避后再试
                time.sleep(1.0 + attempt * 1.5)
                continue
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


def _nobg_index_path(data_dir: str | os.PathLike[str]) -> Path:
    return _icons_root(data_dir) / "wiki" / _NOBG_INDEX_FILE


def _parse_nobg_items(files: dict[str, str]) -> dict[str, str]:
    """把 ``无背景-分类-物品名.png`` 文件名解析成 物品名 → 图片直链。

    分类本身可能带连字符（如 ``野生生物-图标-月萤虫``），物品名取最后一段。
    """
    items: dict[str, str] = {}
    for filename, url in files.items():
        filename = str(filename or "").strip()
        url = str(url or "").strip()
        if not filename.startswith(_NOBG_PREFIX + "-") or not url:
            continue
        stem = filename[len(_NOBG_PREFIX) + 1 :]
        if stem.lower().endswith(".png"):
            stem = stem[:-4]
        item_name = stem.rsplit("-", 1)[-1].strip()
        if item_name:
            items.setdefault(item_name, url)
    return items


def _fetch_nobg_index(timeout: float = 12.0) -> dict[str, str] | None:
    """抓取 BWIKI 原神分站全部「无背景」文件的文件名与图片直链（约 6 次 API 分页）。"""
    files: dict[str, str] = {}
    cont: str | None = None
    referer = f"{_BWIKI_BASE}ys/"
    for _ in range(40):
        params = {
            "action": "query",
            "list": "allimages",
            "aiprefix": _NOBG_PREFIX,
            "ailimit": "500",
            "format": "json",
        }
        if cont:
            params["aicontinue"] = cont
        url = f"{_BWIKI_BASE}ys/api.php?{urllib.parse.urlencode(params)}"
        text, status = _fetch_text(url, timeout=timeout, referer=referer)
        if status != "ok":
            return None
        try:
            payload = json.loads(text)
        except Exception:
            return None
        for image in payload.get("query", {}).get("allimages", []) or []:
            name = str(image.get("name") or "").strip()
            image_url = str(image.get("url") or "").strip()
            if name and image_url:
                files[name] = image_url
        cont = (payload.get("continue") or {}).get("aicontinue")
        if not cont:
            break
        time.sleep(0.25)
    if not files:
        return None
    items = _parse_nobg_items(files)
    return items or None


def _read_nobg_cache(path: Path) -> tuple[dict[str, str] | None, float]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None, 0.0
    if not isinstance(raw, dict):
        return None, 0.0
    items = raw.get("items")
    if not isinstance(items, dict) or not items:
        return None, 0.0
    try:
        fetched_at = float(raw.get("fetchedAt") or 0.0)
    except (TypeError, ValueError):
        fetched_at = 0.0
    return {str(k): str(v) for k, v in items.items() if k and v}, fetched_at


def _load_nobg_index(
    data_dir: str | os.PathLike[str], *, allow_refresh: bool = True
) -> dict[str, str] | None:
    """读取原神「无背景」图标索引（优先内存 / 本地缓存，过期后向 BWIKI 刷新）。"""
    path = _nobg_index_path(data_dir)
    cache_key = str(path)
    cached = _NOBG_MEM.get(cache_key)
    if cached:
        return cached
    disk_items, fetched_at = _read_nobg_cache(path)
    if disk_items and (time.time() - fetched_at) < _NOBG_INDEX_TTL:
        _NOBG_MEM[cache_key] = disk_items
        return disk_items
    if not allow_refresh:
        return disk_items
    with _NOBG_LOCK:
        cached = _NOBG_MEM.get(cache_key)
        if cached:
            return cached
        disk_items, fetched_at = _read_nobg_cache(path)
        if disk_items and (time.time() - fetched_at) < _NOBG_INDEX_TTL:
            _NOBG_MEM[cache_key] = disk_items
            return disk_items
        failed_at = _NOBG_FAILED_AT.get(cache_key, 0.0)
        if time.time() - failed_at < _NOBG_FAIL_COOLDOWN:
            return disk_items
        fetched = _fetch_nobg_index()
        if fetched:
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                temp = path.with_suffix(f".{threading.get_ident()}.tmp")
                temp.write_text(
                    json.dumps(
                        {"fetchedAt": int(time.time()), "items": fetched},
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
                os.replace(temp, path)
            except OSError:
                pass
            _NOBG_FAILED_AT.pop(cache_key, None)
            _NOBG_MEM[cache_key] = fetched
            return fetched
        _NOBG_FAILED_AT[cache_key] = time.time()
        return disk_items


def _fetch_nobg_icon(
    data_dir: str | os.PathLike[str],
    target: Path,
    name: str,
    *,
    timeout: float = 10.0,
) -> str:
    """从 BWIKI 原神分站「无背景」文件索引下载透明底物品图标。"""
    title = str(name or "").strip()
    if not title:
        return "missing"
    index = _load_nobg_index(data_dir)
    if index is None:
        return "error"
    url = index.get(title) or index.get(title.translate(_TRADITIONAL_SWAP)) or ""
    if not url:
        return "missing"
    return _download_icon_url(
        target,
        url,
        timeout=timeout,
        referer=f"{_BWIKI_BASE}ys/",
        require_transparent=True,
    )


def _bwiki_original_image_url(url: str) -> str:
    """把 patchwiki 缩略图地址还原为原图直链（去掉 /thumb/ 与 /NNpx- 段）。"""
    if "/images/" not in url or "/thumb/" not in url:
        return url
    prefix, rest = url.split("/images/", 1)
    parts = rest.split("/")
    if len(parts) >= 5 and parts[1] == "thumb":
        return f"{prefix}/images/{parts[0]}/" + "/".join(parts[2:-1])
    return url


def _parse_bwiki_list_items(text: str, kind: str) -> dict[str, str]:
    """解析 BWIKI 图鉴 / 筛选列表页：物品名 → 图标原图直链。"""
    items: dict[str, str] = {}
    if kind == "wxnn":
        # 无限暖暖：列表页图标 alt 形如「道具星光微尘.png」
        for tag in _IMG_TAG_RE.findall(text):
            alt = _html_attr(tag, "alt").strip()
            if not alt.startswith("道具") or not alt.lower().endswith(".png"):
                continue
            name = alt[len("道具") : -4].strip()
            if not name:
                continue
            url = _bwiki_tag_image_url(tag)
            if url:
                items.setdefault(name, _bwiki_original_image_url(url))
    elif kind == "ap":
        # 蓝色星原：物品卡片结构为 <img …/><span class="common_item-name">名称</span>
        for match in _COMMON_ITEM_NAME_RE.finditer(text):
            name = match.group("name").strip()
            if not name:
                continue
            prefix = text[max(0, match.start() - 1600) : match.start()]
            for tag in reversed(_IMG_TAG_RE.findall(prefix)):
                url = _bwiki_tag_image_url(tag)
                if url:
                    items.setdefault(name, _bwiki_original_image_url(url))
                    break
    elif kind == "stellasora":
        # 星塔旅人：道具筛选列表的图标 alt 直接是物品名
        for tag in _IMG_TAG_RE.findall(text):
            alt = _html_attr(tag, "alt").strip()
            if not alt or alt.startswith("道具 icon") or alt.lower().startswith("icon "):
                continue
            if alt.lower().endswith(".png"):
                alt = alt[:-4].strip()
            if not alt:
                continue
            url = _bwiki_tag_image_url(tag)
            if url:
                items.setdefault(alt, _bwiki_original_image_url(url))
    return items


def _parse_mysqil_items(text: str) -> dict[str, str]:
    """解析异环 Wiki（环世全鉴）数据库页的 item-card：data-name + 图标地址。"""
    items: dict[str, str] = {}
    for match in _MYSQIL_ITEM_RE.finditer(text):
        name = html.unescape(match.group("name")).strip()
        src = match.group("src").strip()
        if not name or not src:
            continue
        url = urllib.parse.urljoin(_MYSQIL_REFERER, src)
        if url.startswith("https://wiki.mysqil.com/"):
            items.setdefault(name, url)
    return items


def _parse_starrail_items(text: str) -> dict[str, str]:
    """解析 StarRailRes 中文 items.json：物品名 → 透明底图标直链。"""
    items: dict[str, str] = {}
    try:
        payload = json.loads(text)
    except Exception:
        return items
    if not isinstance(payload, dict):
        return items
    for entry in payload.values():
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name") or "").strip()
        icon = str(entry.get("icon") or "").strip()
        if not name or not icon:
            continue
        items.setdefault(name, urllib.parse.urljoin(_STARRAIL_ASSET_BASE, icon))
    return items


def _parse_schale_currency(text: str) -> dict[str, str]:
    """解析 SchaleDB 中文 currency.json：货币名（含别名）→ 图标直链。"""
    items: dict[str, str] = {}
    try:
        payload = json.loads(text)
    except Exception:
        return items
    if not isinstance(payload, list):
        return items
    for entry in payload:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("Name") or "").strip().split("\n", 1)[0].strip()
        icon = str(entry.get("Icon") or "").strip()
        if not name or not icon:
            continue
        url = f"{_SCHALE_ASSET_BASE}images/item/icon/{icon}.webp"
        items.setdefault(name, url)
    for alias, canonical in _BA_CURRENCY_ALIASES.items():
        if canonical in items:
            items.setdefault(alias, items[canonical])
    return items


def _parse_fz_items(text: str) -> dict[str, str]:
    """解析 fz.wiki「物品」条目的 contentJson：物品名 → 图标直链。"""
    items: dict[str, str] = {}
    try:
        payload = json.loads(text)
    except Exception:
        return items

    def walk(node: object) -> None:
        if isinstance(node, dict):
            name = node.get("name")
            icon = node.get("iconUrl")
            if isinstance(icon, str) and icon.startswith("http"):
                if isinstance(name, str) and name.strip():
                    items.setdefault(name.strip(), icon)
                elif isinstance(name, dict):
                    zh = name.get("zh")
                    if isinstance(zh, str) and zh.strip():
                        items.setdefault(zh.strip(), icon)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(payload)
    return items


def _fetch_wiki_index(slug: str, timeout: float = 12.0) -> dict[str, str] | None:
    """抓取不带独立物品词条的分站图鉴列表，返回 物品名 → 图标直链。"""
    if slug == "zmd":
        text, status = _fetch_text(
            _FZ_ZMD_ITEMS_URL,
            timeout=max(timeout, 30.0),
            referer=_FZ_REFERER,
        )
        if status != "ok":
            return None
        items = _parse_fz_items(text)
        if not items:
            return None
        for name, url in _ZMD_FZ_EXTRA_ICONS.items():
            items.setdefault(name, url)
        return items
    if slug == "ba":
        text, status = _fetch_text(
            _SCHALE_CURRENCY_URL, timeout=timeout, referer=_SCHALE_REFERER
        )
        if status != "ok":
            return None
        return _parse_schale_currency(text) or None
    if slug == "sr":
        for index_url in _STARRAIL_INDEX_URLS:
            text, status = _fetch_text(
                index_url, timeout=max(timeout, 35.0), referer="https://github.com/"
            )
            if status != "ok":
                continue
            parsed = _parse_starrail_items(text)
            if parsed:
                return parsed
        return None
    if slug == "yh":
        text, status = _fetch_text(
            _MYSQIL_DATABASE_URL, timeout=timeout, referer=_MYSQIL_REFERER
        )
        if status != "ok":
            return None
        return _parse_mysqil_items(text) or None
    page = _BWIKI_LIST_PAGES.get(slug)
    if not page:
        return None
    title, kind = page
    base = f"{_BWIKI_BASE}{slug}/"
    text, status = _fetch_text(
        base + urllib.parse.quote(title, safe="/"), timeout=timeout, referer=base
    )
    if status != "ok":
        return None
    return _parse_bwiki_list_items(text, kind) or None


def _wiki_index_path(data_dir: str | os.PathLike[str], slug: str) -> Path:
    return _icons_root(data_dir) / "wiki" / f"{slug}-items-index.json"


def _read_wiki_index(path: Path) -> tuple[dict[str, str] | None, float]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None, 0.0
    if not isinstance(raw, dict):
        return None, 0.0
    items = raw.get("items")
    if not isinstance(items, dict) or not items:
        return None, 0.0
    try:
        fetched_at = float(raw.get("fetchedAt") or 0.0)
    except (TypeError, ValueError):
        fetched_at = 0.0
    return {str(k): str(v) for k, v in items.items() if k and v}, fetched_at


def _load_wiki_index(
    data_dir: str | os.PathLike[str], slug: str, *, allow_refresh: bool = True
) -> dict[str, str] | None:
    """读取图鉴列表索引（内存 → 磁盘缓存 → 过期后联网刷新）。"""
    path = _wiki_index_path(data_dir, slug)
    cache_key = str(path)
    cached = _WIKI_INDEX_MEM.get(cache_key)
    if cached:
        return cached
    disk_items, fetched_at = _read_wiki_index(path)
    if disk_items and (time.time() - fetched_at) < _WIKI_INDEX_TTL:
        _WIKI_INDEX_MEM[cache_key] = disk_items
        return disk_items
    if not allow_refresh:
        return disk_items
    with _WIKI_INDEX_LOCK:
        cached = _WIKI_INDEX_MEM.get(cache_key)
        if cached:
            return cached
        disk_items, fetched_at = _read_wiki_index(path)
        if disk_items and (time.time() - fetched_at) < _WIKI_INDEX_TTL:
            _WIKI_INDEX_MEM[cache_key] = disk_items
            return disk_items
        failed_at = _WIKI_INDEX_FAILED_AT.get(cache_key, 0.0)
        if time.time() - failed_at < _WIKI_INDEX_FAIL_COOLDOWN:
            return disk_items
        fetched = _fetch_wiki_index(slug)
        if fetched:
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                temp = path.with_suffix(f".{threading.get_ident()}.tmp")
                temp.write_text(
                    json.dumps(
                        {"fetchedAt": int(time.time()), "items": fetched},
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
                os.replace(temp, path)
            except OSError:
                pass
            _WIKI_INDEX_FAILED_AT.pop(cache_key, None)
            _WIKI_INDEX_MEM[cache_key] = fetched
            return fetched
        _WIKI_INDEX_FAILED_AT[cache_key] = time.time()
        return disk_items


def _fetch_indexed_icon(
    data_dir: str | os.PathLike[str],
    target: Path,
    name: str,
    slug: str,
    *,
    timeout: float = 10.0,
) -> str:
    """从图鉴列表索引下载图标；索引不可用时返回 error，未收录返回 missing。"""
    title = str(name or "").strip()
    if not title:
        return "missing"
    index = _load_wiki_index(data_dir, slug)
    if index is None:
        return "error"
    url = (
        index.get(title)
        or index.get(title.translate(_TRADITIONAL_SWAP))
        or index.get(html.unescape(title))
        or ""
    )
    if not url:
        return "missing"
    if slug == "sr":
        # StarRailRes 图标路径在各 CDN 镜像间通用（.../icon/item/xxx.png），逐个回退
        tail = url.split("/icon/", 1)[-1]
        candidates = [
            f"{base}icon/{tail}" for base in _STARRAIL_ASSET_BASES
        ] if tail else [url]
        saw_missing = False
        saw_error = False
        for candidate in candidates:
            result = _download_icon_url(
                target,
                candidate,
                timeout=timeout,
                referer="https://github.com/",
                require_transparent=True,
            )
            if result == "ok":
                return "ok"
            if result == "missing":
                saw_missing = True
            else:
                saw_error = True
        return "missing" if saw_missing and not saw_error else "error"
    if slug == "yh":
        referer = _MYSQIL_REFERER
    elif slug == "ba":
        referer = _SCHALE_REFERER
    elif slug == "zmd":
        referer = _FZ_REFERER
    else:
        referer = f"{_BWIKI_BASE}{slug}/"
    return _download_icon_url(
        target,
        url,
        timeout=timeout,
        referer=referer,
        require_transparent=slug in _INDEX_REQUIRE_TRANSPARENT_SLUGS,
    )


def _fetch_wiki_icon(
    target: Path,
    name: str,
    slug: str,
    timeout: float = 10.0,
    *,
    data_dir: str | os.PathLike[str] | None = None,
    require_transparent: bool = False,
) -> str:
    if slug in _WIKI_INDEX_SLUGS and data_dir is not None:
        # 先查图鉴列表页索引（覆盖没有独立词条的游戏），未收录再回退物品页解析
        status = _fetch_indexed_icon(data_dir, target, name, slug, timeout=timeout)
        if status in ("ok", "error"):
            return status
    if slug == "ys" and data_dir is not None:
        # 原神优先取「无背景」透明底图标；索引里没有时再回退物品页首图（仅接受透明底）
        status = _fetch_nobg_icon(data_dir, target, name, timeout=timeout)
        if status in ("ok", "error"):
            return status
        url, page_status = _bwiki_icon_url(slug, name, timeout=timeout)
        if page_status != "ok" or not url:
            return page_status
        return _download_icon_url(
            target,
            url,
            timeout=timeout,
            referer=f"{_BWIKI_BASE}{slug}/",
            require_transparent=True,
        )
    url, status = _bwiki_icon_url(slug, name, timeout=timeout)
    if status != "ok" or not url:
        return status
    return _download_icon_url(
        target,
        url,
        timeout=timeout,
        referer=f"{_BWIKI_BASE}{slug}/",
        require_transparent=require_transparent or slug in _INDEX_REQUIRE_TRANSPARENT_SLUGS,
    )


def _fetch_icon(
    target: Path,
    icon_id: str,
    name: str = "",
    timeout: float = 10.0,
    *,
    data_dir: str | os.PathLike[str] | None = None,
) -> str:
    """下载原神图标：直连源 + BWIKI 原神分站（无背景透明底），返回 ok / missing / error。"""
    saw_missing = False
    saw_error = False
    for url in _icon_urls(icon_id):
        status = _download_icon_url(
            target, url, timeout=timeout, require_transparent=True
        )
        if status == "ok":
            return "ok"
        if status == "missing":
            saw_missing = True
        else:
            saw_error = True
    if name:
        status = _fetch_wiki_icon(
            target,
            name,
            "ys",
            timeout=timeout,
            data_dir=data_dir,
            require_transparent=True,
        )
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

    # 原神内置映射：保留旧缓存路径与 Hutao / Enka 快速直连源；只接受透明底图标
    if slug in ("", "ys"):
        icon_id = icon_id_for(key)
        if icon_id:
            raw = _icons_root(data_dir) / f"{icon_id}.png"
            if _valid_icon_file(raw, transparent=True):
                return raw, "ok"
            builtin = _builtin_icon_path(icon_id)
            if _valid_icon_file(builtin, transparent=True):
                try:
                    raw.parent.mkdir(parents=True, exist_ok=True)
                    temp = raw.with_suffix(f".{threading.get_ident()}.tmp")
                    temp.write_bytes(builtin.read_bytes())
                    os.replace(temp, raw)
                    return raw, "ok"
                except OSError:
                    return builtin, "ok"
            if not allow_download:
                return None, "missing"
            marker = _missing_marker(data_dir, icon_id)
            if _marker_recent(marker):
                return None, "missing"
            status = _fetch_icon(raw, icon_id, name=key, timeout=timeout, data_dir=data_dir)
            if status == "ok":
                return raw, "ok"
            if status == "missing":
                _touch_marker(marker)
            return None, status

    # 已知游戏：按对应 BWIKI 分站查找
    if slug:
        raw = _wiki_icon_path(data_dir, key, slug)
        if _valid_icon_for_wiki(raw, slug):
            return raw, "ok"
        if not allow_download:
            return None, "missing"
        marker = _missing_marker(data_dir, _wiki_missing_key(key, slug))
        if _marker_recent(marker):
            return None, "missing"
        status = _fetch_wiki_icon(
            raw,
            key,
            slug,
            timeout=timeout,
            data_dir=data_dir,
            require_transparent=(slug == "ys"),
        )
        if status == "ok":
            return raw, "ok"
        if status == "missing":
            _touch_marker(marker)
        return None, status

    # 没有游戏提示：先命中任意分站的已有缓存，否则依次尝试各分站
    for candidate in _FALLBACK_WIKIS:
        raw = _wiki_icon_path(data_dir, key, candidate)
        if _valid_icon_for_wiki(raw, candidate):
            return raw, "ok"
    if not allow_download:
        return None, "missing"
    marker = _missing_marker(data_dir, f"wiki-all-{_name_key(key)}")
    if _marker_recent(marker):
        return None, "missing"
    statuses: list[str] = []
    for candidate in _FALLBACK_WIKIS:
        raw = _wiki_icon_path(data_dir, key, candidate)
        status = _fetch_wiki_icon(
            raw,
            key,
            candidate,
            timeout=timeout,
            data_dir=data_dir,
            require_transparent=(candidate == "ys"),
        )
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
        raw_stat = raw.stat()
        if (
            thumb.is_file()
            and thumb.stat().st_size > 32
            and thumb.stat().st_mtime >= raw_stat.st_mtime
        ):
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
                if _valid_icon_file(_icons_root(data_dir) / f"{icon_id}.png", transparent=True):
                    continue
                if _valid_icon_file(_builtin_icon_path(icon_id), transparent=True):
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
            if _valid_icon_for_wiki(_wiki_icon_path(data_dir, name, slug), slug):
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
            _valid_icon_for_wiki(_wiki_icon_path(data_dir, name, candidate), candidate)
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