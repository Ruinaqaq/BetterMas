"""活动日历：活动源同步、时效台账与未来 7 天时间线。

从 SRA 公开活动接口（starrailassistant.top，与宿主首页 / 游戏日历同源）读取所选游戏的
活动起止时间，换算成活动台账并生成未来 7 天时间线。接口时间为北京时间、不带时区。

本模块只依赖标准库，不碰宿主与配置；落盘、调度与路由在 plugin.py。
"""

from __future__ import annotations

import asyncio
import hashlib
import html
import json
import math
import os
import re
import tempfile
import urllib.error
import urllib.request
from collections.abc import Awaitable, Callable, Iterable, Mapping
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

UTC8 = timezone(timedelta(hours=8))
DAY = timedelta(days=1)

STORE_FILENAME = "activity_calendar.json"
STORE_VERSION = 1

SRA_ACTIVITY_BASE = "https://starrailassistant.top/api/v1/activity"
#: 可选活动源（与宿主游戏日历的 SRA 兜底源一致）：(游戏标识, 展示名)
SRA_GAMES: tuple[tuple[str, str], ...] = (
    ("ys", "原神"),
    ("sr", "星穹铁道"),
    ("zzz", "绝区零"),
    ("ww", "鸣潮"),
    ("ak", "明日方舟"),
    ("end", "终末地"),
    ("nte", "异环"),
    ("xtlr", "星塔旅人"),
)
SRA_GAME_LABELS: dict[str, str] = dict(SRA_GAMES)

SRA_TIMEOUT_SECONDS = 20
#: 活动结束超过该时长后仍未出现在最新活动列表里，就从台账中移除
ACTIVITY_STALE_HOURS = 24
#: 结束前不超过该天数的进行中活动标记为「即将结束」
ENDING_SOON_DAYS = 3
#: 未来时间线覆盖的自然日天数（含当天）
TIMELINE_DAYS = 7
#: 活动同步间隔（小时）
MIN_INTERVAL_HOURS = 1
MAX_INTERVAL_HOURS = 48
DEFAULT_INTERVAL_HOURS = 6
MAX_ACTIVITY_NAME = 80
MAX_ACTIVITY_COVER = 500
MAX_SYNC_MESSAGE = 300
#: 活动头图本地缓存目录（相对 data/bettermas）
COVER_DIR_NAME = "activity_covers"
MAX_COVER_BYTES = 5 * 1024 * 1024
_COVER_NAME_RE = re.compile(r"^[0-9a-f]{24}\.(?:jpg|png|webp|gif)$")
COVER_MEDIA_TYPES = {
    "jpg": "image/jpeg",
    "png": "image/png",
    "webp": "image/webp",
    "gif": "image/gif",
}
#: 明日方舟 SRA 数据不带配图，用 PRTS 活动一览补齐
PRTS_ACTIVITY_URL = "https://prts.wiki/w/%E6%B4%BB%E5%8A%A8%E4%B8%80%E8%A7%88"
PRTS_HEADERS = {"User-Agent": "AUTO-MAS"}
_PRTS_ROW = re.compile(r"<tr>(.*?)</tr>", re.S)
_PRTS_CELL = re.compile(r"<td[^>]*>(.*?)</td>", re.S)
_PRTS_NAME = re.compile(r"<a[^>]*>(.*?)</a>", re.S)
_PRTS_IMAGE = re.compile(r'src="(https://media\.prts\.wiki/[^"]+)"')
_PRTS_THUMB_WIDTH = re.compile(r"/\d+px-")
_PRTS_TAG = re.compile(r"<[^>]+>")
_PRTS_START = re.compile(r"(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2})")

#: 原神 SRA 缺配图的活动用官方活动公告横幅补齐
MIHOYO_ANN_LIST_URL = (
    "https://hk4e-api.mihoyo.com/common/hk4e_cn/announcement/api/getAnnList"
    "?game=hk4e&game_biz=hk4e_cn&lang=zh-cn&bundle_id=hk4e_cn"
    "&platform=pc&region=cn_gf01&level=55&uid=100000000"
)
MIHOYO_HEADERS = {"Accept": "application/json", "User-Agent": "AutoMas-BetterMas-ActivityCalendar"}

#: 星穹铁道 SRA 缺配图的活动用 Biligame 活动一览补齐
BILIGAME_SR_ACTIVITY_URL = "https://wiki.biligame.com/sr/%E6%B4%BB%E5%8A%A8%E4%B8%80%E8%A7%88"
BILIGAME_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Referer": "https://wiki.biligame.com/sr/",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
}
_HTML_IMG = re.compile(r"<img\b[^>]*>", re.I)
_HTML_ATTR_ALT = re.compile(r'\balt="([^"]*)"', re.I)
_HTML_ATTR_SRC = re.compile(r'\bsrc="([^"]+)"', re.I)
_HTML_THUMB_SUFFIX = re.compile(r"/\d+px-[^/]+$")

#: 绝区零官方公告接口（只取「…活动说明」公告的横幅，补齐 SRA 缺图活动）
ZZZ_ANN_LIST_URL = (
    "https://announcement-api.mihoyo.com/common/nap_cn/announcement/api/getAnnList"
    "?game=nap&game_biz=nap_cn&lang=zh-cn&bundle_id=nap_cn"
    "&platform=pc&region=prod_gf_cn&level=60&uid=100000000"
)

#: 异环 NodWiki 活动列表（服务端 HTML 内含每个活动的官方活动背景图）
NTE_NODWIKI_EVENTS_URL = "https://nod.wiki/zh-cn/nte/wiki?nte=events"
_NODWIKI_CARD = re.compile(
    r'<a\b[^>]*class="[^"]*\bev-card\b[^"]*"[^>]*>(.*?)</a>', re.S | re.I
)
_NODWIKI_TITLE = re.compile(r"<strong[^>]*>(.*?)</strong>", re.S | re.I)
_NODWIKI_CI = re.compile(r'data-ci-r2="([^"]+)"', re.I)
_NODWIKI_TAG = re.compile(r"<[^>]+>")

#: 星塔旅人官方公告列表（活动说明的 thumbnail 即活动封面）
XTLR_NEWS_URL = "https://stellasora.yostar.cn/api/resource/news?index={index}"
XTLR_NEWS_PAGES = 6
XTLR_HEADERS = {
    "Accept": "application/json,text/plain,*/*",
    "Referer": "https://stellasora.yostar.cn/",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
}

#: 没有稳定动态图源的常驻玩法 / 尚未发布公告的活动，使用随插件打包的活动图
#: （动态图源全部不可用时也会作为兜底，保证每个活动都有封面）
STATIC_ACTIVITY_COVERS: tuple[tuple[str, str, str], ...] = (
    ("ys", "幻想真境剧诗", "ys-theater.jpg"),
    ("ys", "深境螺旋", "ys-abyss.jpg"),
    ("ys", "风之歌与花之名", "ys-windsong.jpg"),
    ("sr", "混沌回忆", "sr-moc.jpg"),
    ("zzz", "满格音浪大作战", "zzz-mange.jpg"),
    ("zzz", "星途赴约", "zzz-xingtu.jpg"),
    ("zzz", "「嗯呢」从天降", "zzz-enen.jpg"),
    ("zzz", "畅所欲言茶话会", "zzz-chahua.jpg"),
    ("zzz", "心意不可思议", "zzz-xinyi.jpg"),
    ("zzz", "启幕编演", "zzz-qimu.jpg"),
    ("zzz", "迷宫诡域", "zzz-migong.jpg"),
    ("zzz", "惊喜派送中", "zzz-jingxi.jpg"),
    ("zzz", "数据悬赏", "zzz-shuju.jpg"),
    ("zzz", "咔嚓！热点追踪", "zzz-kacha.jpg"),
    ("nte", "环期赏令", "nte-huanqi-ling.jpg"),
    ("nte", "异象竞逐", "nte-yixiang.jpg"),
    ("nte", "昔日旧影", "nte-xiri.jpg"),
    ("nte", "环期赠礼", "nte-huanqi-gift.jpg"),
    ("nte", "零度同行", "nte-lingdu.jpg"),
    ("nte", "活力焕能", "nte-huoli.jpg"),
    ("ww", "风之所向", "ww-fengzhi.jpg"),
    ("xtlr", "紧急悬赏", "xtlr-xuanshang.jpg"),
    ("xtlr", "灾变防线", "xtlr-zaiabian.jpg"),
    ("xtlr", "巅峰巡回", "xtlr-xunhui.jpg"),
)
STATIC_ACTIVITY_COVER_DIR = Path("ui") / "assets" / "activity"

_STATUS_ORDER = {"ending": 0, "ongoing": 0, "upcoming": 1, "ended": 2}
_SYNC_FETCH_TIMEOUT = SRA_TIMEOUT_SECONDS


# ==================== 基础工具 ====================


def to_tz(value: datetime) -> datetime:
    """统一转成 UTC+8；无时区的按 UTC+8 解释。"""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC8)
    return value.astimezone(UTC8)


def iso(value: datetime) -> str:
    return to_tz(value).isoformat()


def parse_time(value: object) -> datetime | None:
    """宽松解析时间：datetime / ISO 串（Z、偏移、无时区按北京时间）/ ``Y/m/d H:M:S``。"""
    if isinstance(value, datetime):
        return to_tz(value)
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed: datetime | None = None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        try:
            parsed = datetime.strptime(text, "%Y/%m/%d %H:%M:%S")
        except ValueError:
            parsed = None
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC8)
    return parsed.astimezone(UTC8)


def game_label(code: object) -> str:
    text = str(code or "").strip()
    return SRA_GAME_LABELS.get(text, text)


def parse_games(value: object) -> list[str]:
    """把配置里的游戏选择归一成合法的游戏标识列表（按 SRA_GAMES 顺序去重）。"""
    if isinstance(value, str):
        raw: Iterable[object] = re.split(r"[,，;；\s]+", value)
    elif isinstance(value, (list, tuple, set)):
        raw = value
    else:
        raw = ()
    picked = {str(item or "").strip().lower() for item in raw if str(item or "").strip()}
    return [code for code, _ in SRA_GAMES if code in picked]


def games_text(value: object) -> str:
    return ",".join(parse_games(value))


def clamp_interval_hours(value: object, fallback: int = DEFAULT_INTERVAL_HOURS) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = fallback
    return max(MIN_INTERVAL_HOURS, min(MAX_INTERVAL_HOURS, number))


def game_options() -> list[dict[str, str]]:
    return [{"value": code, "label": label} for code, label in SRA_GAMES]


# ==================== 活动源解析与抓取 ====================


def activity_external_key(source: str, name: str, start_at: datetime | None) -> str:
    """活动的幂等键：游戏源 + 开始日期 + 活动名（复刻换开始日期即视为新活动）。"""
    stamp = f"{to_tz(start_at):%Y%m%d}" if start_at is not None else "na"
    return f"sra:{source}:{stamp}:{name}"[:120]


def activity_cover(value: object) -> str:
    """清洗活动头图地址：只保留 http/https 链接，非法或缺失时返回空串。"""
    text = str(value or "").strip()
    if not text or len(text) > MAX_ACTIVITY_COVER:
        return ""
    if not re.match(r"^https?://", text, flags=re.IGNORECASE):
        return ""
    return text


def parse_sra_payload(
    payload: object, *, source: str, now: datetime
) -> list[dict[str, Any]]:
    """解析 SRA 活动列表：丢弃结束超过 24 小时的活动，其余换算成台账条目。

    SRA 的版本封面只是整期版本宣传图，不是单个活动的配图；缺图活动先留空，
    由同步阶段按游戏从官方公告 / 维基 / 随插件打包的活动图里补齐。
    """
    if not isinstance(payload, dict):
        return []
    items = payload.get("activities")
    if not isinstance(items, list):
        return []
    horizon = to_tz(now) - timedelta(hours=ACTIVITY_STALE_HOURS)
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in items:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name") or "").strip()
        if not name:
            continue
        start_at = parse_time(entry.get("startTime"))
        end_at = parse_time(entry.get("endTime"))
        if end_at is None or end_at < horizon:
            continue
        if start_at is not None and start_at > end_at:
            start_at = None
        key = activity_external_key(source, name, start_at)
        if key in seen:
            continue
        seen.add(key)
        own_cover = activity_cover(entry.get("cover"))
        out.append(
            {
                "externalKey": key,
                "game": source,
                "name": name[:MAX_ACTIVITY_NAME],
                "startAt": iso(start_at) if start_at is not None else None,
                "endAt": iso(end_at),
                "cover": own_cover,
                "coverFallback": False,
            }
        )
    return out


def fetch_sra_activities_sync(source: str) -> dict[str, Any]:
    """取某个游戏的 SRA 活动 JSON；失败抛 ValueError（中文原因，可直接写进同步状态）。"""
    url = f"{SRA_ACTIVITY_BASE}/{source}.json"
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": "AutoMas-BetterMas-ActivityCalendar",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=SRA_TIMEOUT_SECONDS) as response:
            if getattr(response, "status", 200) != 200:
                raise ValueError(f"HTTP {response.status}")
            raw = response.read()
    except urllib.error.HTTPError as error:
        raise ValueError(f"HTTP {error.code}") from None
    except (urllib.error.URLError, OSError, TimeoutError) as error:
        reason = getattr(error, "reason", error)
        raise ValueError(str(reason)) from None
    try:
        payload = json.loads(raw.decode("utf-8", errors="replace"))
    except ValueError:
        raise ValueError("返回内容不是有效的 JSON") from None
    if not isinstance(payload, dict):
        raise ValueError("活动数据格式无法识别")
    return payload


async def fetch_sra_activities(source: str) -> dict[str, Any]:
    return await asyncio.to_thread(fetch_sra_activities_sync, source)


Fetcher = Callable[[str], Awaitable[Mapping[str, Any]]]


# ==================== 活动头图缓存 ====================


def cover_cache_dir(data_dir: str | os.PathLike[str]) -> Path:
    return Path(data_dir) / COVER_DIR_NAME


def normalize_cover_cache(value: object) -> str:
    """校验本地头图缓存文件名，只接受 SHA1 前缀 + 常见图片后缀。"""
    text = str(value or "").strip().lower()
    return text if _COVER_NAME_RE.match(text) else ""


def cover_media_type(name: object) -> str:
    text = normalize_cover_cache(name)
    if not text:
        return "application/octet-stream"
    return COVER_MEDIA_TYPES.get(text.rsplit(".", 1)[-1], "application/octet-stream")


def cover_file_path(
    data_dir: str | os.PathLike[str], name: object
) -> Path | None:
    safe = normalize_cover_cache(name)
    if not safe:
        return None
    return cover_cache_dir(data_dir) / safe


def _cover_url_key(url: str) -> str:
    return hashlib.sha1(url.encode("utf-8")).hexdigest()[:24]


def _sniff_image(data: bytes) -> tuple[str, str] | None:
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg", "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png", "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp", "image/webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif", "image/gif"
    return None


def _trim_biligame_activity_frame(data: bytes) -> bytes:
    """裁掉 Biligame 星铁活动图里自带的游戏公告窗口深色边框。

    活动一览里的截图是 690×320（约 2.15:1）：外圈 4px 深色窗口边 + 3px 浅色描边，
    顶部还有 14px 深色标题栏 + 3px 浅色描边。只处理同比例模板图，失败时保持原图。
    """
    try:
        from io import BytesIO

        from PIL import Image
    except ImportError:
        return data
    try:
        with Image.open(BytesIO(data)) as image:
            width, height = image.size
            if width < 80 or height < 80:
                return data
            ratio = width / height
            if ratio < 2.0 or ratio > 2.3:
                return data
            left = max(4, round(width * 7 / 690))
            right = max(4, round(width * 7 / 690))
            top = max(8, round(height * 17 / 320))
            bottom = max(4, round(height * 7 / 320))
            if width - left - right < 40 or height - top - bottom < 40:
                return data
            cropped = image.convert("RGB").crop(
                (left, top, width - right, height - bottom)
            )
            out = BytesIO()
            if data.startswith(b"\x89PNG\r\n\x1a\n"):
                cropped.save(out, "PNG", optimize=True)
            elif data.startswith(b"\xff\xd8\xff"):
                cropped.save(out, "JPEG", quality=90, optimize=True)
            elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
                cropped.save(out, "WEBP", quality=90)
            else:
                return data
            return out.getvalue()
    except Exception:  # noqa: BLE001 - 图片处理失败时退回原图，不影响同步
        return data


def cache_cover_sync(
    url: object, cache_dir: str | os.PathLike[str] | None
) -> str:
    """下载并缓存活动头图到本地，返回安全文件名；失败返回空串。

    活动源图片多为第三方图床，浏览器直连可能被防盗链/网络环境拦掉，
    同步时顺手落盘，页面统一走本地接口取图。
    """
    link = activity_cover(url)
    if not link or cache_dir is None:
        return ""
    directory = Path(cache_dir)
    is_biligame = "biligame.com" in link
    key_source = f"biligame-frame-v1:{link}" if is_biligame else link
    key = _cover_url_key(key_source)
    try:
        for suffix in COVER_MEDIA_TYPES:
            existing = directory / f"{key}.{suffix}"
            if existing.is_file() and 0 < existing.stat().st_size <= MAX_COVER_BYTES:
                return existing.name
    except OSError:
        pass
    headers = {
        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
        ),
    }
    if "hdslb.com" in link or "bilibili.com" in link:
        headers["Referer"] = "https://www.bilibili.com/"
    elif is_biligame:
        headers["Referer"] = "https://wiki.biligame.com/"
    try:
        request = urllib.request.Request(link, headers=headers)
        with urllib.request.urlopen(request, timeout=SRA_TIMEOUT_SECONDS) as response:
            raw = response.read(MAX_COVER_BYTES + 1)
    except (urllib.error.URLError, OSError, TimeoutError, ValueError):
        return ""
    if not raw or len(raw) > MAX_COVER_BYTES:
        return ""
    if is_biligame:
        raw = _trim_biligame_activity_frame(raw)
    sniffed = _sniff_image(raw)
    if sniffed is None:
        return ""
    filename = f"{key}.{sniffed[0]}"
    try:
        directory.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(
            prefix=".cover.", suffix=".tmp", dir=str(directory)
        )
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(raw)
            os.replace(temp_name, directory / filename)
        except BaseException:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
            raise
    except OSError:
        return ""
    return filename


async def cache_cover(url: object, cache_dir: str | os.PathLike[str] | None) -> str:
    return await asyncio.to_thread(cache_cover_sync, url, cache_dir)


def prune_cover_cache(
    data_dir: str | os.PathLike[str], activities: Iterable[Mapping[str, Any]]
) -> None:
    """清理不再被任何活动引用的缓存头图。"""
    directory = cover_cache_dir(data_dir)
    if not directory.is_dir():
        return
    keep = {
        normalize_cover_cache(row.get("coverCache"))
        for row in activities
        if isinstance(row, Mapping)
    }
    keep.discard("")
    try:
        for child in directory.iterdir():
            if child.is_file() and child.name not in keep:
                try:
                    child.unlink()
                except OSError:
                    pass
    except OSError:
        pass


def _prts_text(fragment: str) -> str:
    return re.sub(r"\s+", " ", _PRTS_TAG.sub("", fragment)).strip()


def _title_key(text: object) -> str:
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", str(text or "").lower())


def fetch_prts_covers_sync() -> dict[str, str]:
    """从 PRTS 活动一览抓取配图索引：按活动名与开始时间双键保存，失败返回空表。"""
    try:
        request = urllib.request.Request(PRTS_ACTIVITY_URL, headers=PRTS_HEADERS)
        with urllib.request.urlopen(request, timeout=SRA_TIMEOUT_SECONDS) as response:
            page = response.read(8 * 1024 * 1024).decode("utf-8", errors="replace")
    except (urllib.error.URLError, OSError, TimeoutError, ValueError):
        return {}
    covers: dict[str, str] = {}
    for row in _PRTS_ROW.findall(page):
        cells = _PRTS_CELL.findall(row)
        if len(cells) < 2:
            continue
        cover_match = _PRTS_IMAGE.search(row)
        if cover_match is None:
            continue
        cover = _PRTS_THUMB_WIDTH.sub("/1300px-", cover_match.group(1))
        cover = activity_cover(cover)
        if not cover:
            continue
        name_match = _PRTS_NAME.search(cells[1])
        if name_match is not None:
            name = _prts_text(name_match.group(1))
            name_key = _title_key(name)
            if name_key:
                covers.setdefault(f"name:{name_key}", cover)
        start_match = _PRTS_START.search(_prts_text(cells[0]))
        if start_match is not None:
            year, month, day, hour, minute = start_match.groups()
            covers.setdefault(f"at:{year}-{month}-{day}T{hour}:{minute}", cover)
    return covers


def _match_prts_cover(entry: Mapping[str, Any], covers: Mapping[str, str]) -> str:
    if not covers:
        return ""
    start_at = parse_time(entry.get("startAt")) if entry.get("startAt") else None
    if start_at is not None:
        exact = covers.get(f"at:{start_at:%Y-%m-%dT%H:%M}")
        if exact:
            return exact
    name_key = _title_key(entry.get("name"))
    if not name_key:
        return ""
    direct = covers.get(f"name:{name_key}")
    if direct:
        return direct
    for key, cover in covers.items():
        if not key.startswith("name:"):
            continue
        candidate = key[5:]
        if candidate and (candidate in name_key or name_key in candidate):
            return cover
    return ""


async def fetch_prts_covers() -> dict[str, str]:
    return await asyncio.to_thread(fetch_prts_covers_sync)


def fetch_mihoyo_ann_covers_sync() -> dict[str, str]:
    """从原神官方公告接口抓取活动公告横幅，返回 归一化标题 -> 横幅地址。"""
    try:
        request = urllib.request.Request(MIHOYO_ANN_LIST_URL, headers=MIHOYO_HEADERS)
        with urllib.request.urlopen(request, timeout=SRA_TIMEOUT_SECONDS) as response:
            raw = response.read(4 * 1024 * 1024)
        payload = json.loads(raw.decode("utf-8", errors="replace"))
    except (urllib.error.URLError, OSError, TimeoutError, ValueError):
        return {}
    data = payload.get("data") if isinstance(payload, Mapping) else None
    groups = data.get("list") if isinstance(data, Mapping) else None
    if not isinstance(groups, list):
        return {}
    covers: dict[str, str] = {}
    for group in groups:
        if not isinstance(group, Mapping):
            continue
        entries = group.get("list")
        if not isinstance(entries, list):
            continue
        for item in entries:
            if not isinstance(item, Mapping):
                continue
            title_key = _title_key(item.get("title"))
            cover = activity_cover(item.get("banner"))
            if title_key and cover:
                covers.setdefault(title_key, cover)
    return covers


def _match_title_cover(entry: Mapping[str, Any], covers: Mapping[str, str]) -> str:
    """把活动名与公告标题做宽松匹配：完整标题优先，其次匹配书名号/引号里的活动名。"""
    if not covers:
        return ""
    name = str(entry.get("name") or "")
    full_key = _title_key(name)
    if full_key and full_key in covers:
        return covers[full_key]
    candidates: list[str] = []
    for segment in re.findall(r"[「『《\"“]([^」』》\"”]+)[」』》\"”]", name):
        key = _title_key(segment)
        if key and key != full_key:
            candidates.append(key)
    if full_key:
        candidates.append(full_key)
    for key in sorted(set(candidates), key=len, reverse=True):
        if len(key) < 2:
            continue
        if key in covers:
            return covers[key]
        if len(key) < 3:
            continue
        for title_key, cover in covers.items():
            if key in title_key or (len(title_key) >= 3 and title_key in key):
                return cover
    return ""


async def fetch_mihoyo_ann_covers() -> dict[str, str]:
    return await asyncio.to_thread(fetch_mihoyo_ann_covers_sync)


def fetch_biligame_sr_covers_sync() -> dict[str, str]:
    """从 Biligame 星穹铁道活动一览抓取活动配图，返回 归一化活动名 -> 图片地址。"""
    try:
        request = urllib.request.Request(
            BILIGAME_SR_ACTIVITY_URL, headers=BILIGAME_HEADERS
        )
        with urllib.request.urlopen(request, timeout=SRA_TIMEOUT_SECONDS) as response:
            page = response.read(8 * 1024 * 1024).decode("utf-8", errors="replace")
    except (urllib.error.URLError, OSError, TimeoutError, ValueError):
        return {}
    covers: dict[str, str] = {}
    for tag in _HTML_IMG.findall(page):
        alt_match = _HTML_ATTR_ALT.search(tag)
        src_match = _HTML_ATTR_SRC.search(tag)
        if alt_match is None or src_match is None:
            continue
        src = html.unescape(src_match.group(1))
        if "patchwiki.biligame.com" not in src:
            continue
        # 去掉 MediaWiki 缩略图前缀，拿到原图地址（活动图通常 690px 宽，足够时间轴使用）。
        original = src.replace("/thumb/", "/", 1)
        original = _HTML_THUMB_SUFFIX.sub("", original)
        cover = activity_cover(original)
        name_key = _title_key(html.unescape(alt_match.group(1)))
        if name_key and cover:
            covers.setdefault(name_key, cover)
    return covers


def _match_activity_name_cover(entry: Mapping[str, Any], covers: Mapping[str, str]) -> str:
    if not covers:
        return ""
    name_key = _title_key(entry.get("name"))
    if not name_key:
        return ""
    if name_key in covers:
        return covers[name_key]
    for candidate, cover in covers.items():
        if len(name_key) < 3 or len(candidate) < 3:
            continue
        if candidate in name_key or name_key in candidate:
            return cover
    return ""


async def fetch_biligame_sr_covers() -> dict[str, str]:
    return await asyncio.to_thread(fetch_biligame_sr_covers_sync)


def fetch_zzz_ann_covers_sync() -> dict[str, str]:
    """从绝区零官方公告接口抓取「…活动说明」横幅，返回 归一化标题 -> 横幅地址。"""
    try:
        request = urllib.request.Request(ZZZ_ANN_LIST_URL, headers=MIHOYO_HEADERS)
        with urllib.request.urlopen(request, timeout=SRA_TIMEOUT_SECONDS) as response:
            raw = response.read(4 * 1024 * 1024)
        payload = json.loads(raw.decode("utf-8", errors="replace"))
    except (urllib.error.URLError, OSError, TimeoutError, ValueError):
        return {}
    data = payload.get("data") if isinstance(payload, Mapping) else None
    groups = data.get("list") if isinstance(data, Mapping) else None
    if not isinstance(groups, list):
        return {}
    covers: dict[str, str] = {}
    for group in groups:
        if not isinstance(group, Mapping):
            continue
        entries = group.get("list")
        if not isinstance(entries, list):
            continue
        for item in entries:
            if not isinstance(item, Mapping):
                continue
            title = re.sub(r"<[^>]+>", "", html.unescape(str(item.get("title") or "")))
            # 只收「活动说明」公告：修改说明 / 维护公告的横幅是通用公告图，会张冠李戴。
            if "活动说明" not in title:
                continue
            title_key = _title_key(title)
            cover = activity_cover(item.get("banner"))
            if title_key and cover:
                covers.setdefault(title_key, cover)
    return covers


async def fetch_zzz_ann_covers() -> dict[str, str]:
    return await asyncio.to_thread(fetch_zzz_ann_covers_sync)


def fetch_nte_nodwiki_covers_sync() -> dict[str, str]:
    """从 NodWiki 异环活动列表抓取每个活动的官方背景图，返回 归一化活动名 -> 图片地址。"""
    headers = {
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Referer": "https://nod.wiki/",
        "User-Agent": BILIGAME_HEADERS["User-Agent"],
    }
    try:
        request = urllib.request.Request(NTE_NODWIKI_EVENTS_URL, headers=headers)
        with urllib.request.urlopen(request, timeout=SRA_TIMEOUT_SECONDS) as response:
            page = response.read(4 * 1024 * 1024).decode("utf-8", errors="replace")
    except (urllib.error.URLError, OSError, TimeoutError, ValueError):
        return {}
    covers: dict[str, str] = {}
    for card in _NODWIKI_CARD.findall(page):
        title_match = _NODWIKI_TITLE.search(card)
        image_match = _NODWIKI_CI.search(card)
        if title_match is None or image_match is None:
            continue
        name = html.unescape(_NODWIKI_TAG.sub("", title_match.group(1))).strip()
        path = html.unescape(image_match.group(1)).strip()
        if not name or not path:
            continue
        cover = activity_cover(urljoin(NTE_NODWIKI_EVENTS_URL, path))
        name_key = _title_key(name)
        if name_key and cover:
            covers.setdefault(name_key, cover)
    return covers


async def fetch_nte_nodwiki_covers() -> dict[str, str]:
    return await asyncio.to_thread(fetch_nte_nodwiki_covers_sync)


def _fetch_xtlr_news_page_sync(index: int) -> list[Mapping[str, Any]]:
    url = XTLR_NEWS_URL.format(index=index)
    try:
        request = urllib.request.Request(url, headers=XTLR_HEADERS)
        with urllib.request.urlopen(request, timeout=SRA_TIMEOUT_SECONDS) as response:
            raw = response.read(4 * 1024 * 1024)
        payload = json.loads(raw.decode("utf-8", errors="replace"))
    except (urllib.error.URLError, OSError, TimeoutError, ValueError):
        return []
    data = payload.get("data") if isinstance(payload, Mapping) else None
    rows = data.get("rows") if isinstance(data, Mapping) else None
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, Mapping)]


async def fetch_xtlr_covers() -> dict[str, list[tuple[float, str]]]:
    """抓取星塔旅人官方公告缩略图，返回 归一化标题 -> [(发布时间毫秒, 图片地址)]。"""
    pages = await asyncio.gather(
        *(
            asyncio.to_thread(_fetch_xtlr_news_page_sync, index)
            for index in range(1, XTLR_NEWS_PAGES + 1)
        )
    )
    covers: dict[str, list[tuple[float, str]]] = {}
    for rows in pages:
        for item in rows:
            title_key = _title_key(item.get("title"))
            cover = activity_cover(item.get("thumbnail"))
            if not title_key or not cover:
                continue
            publish_raw = item.get("publishTime")
            published = (
                float(publish_raw)
                if isinstance(publish_raw, (int, float)) and not isinstance(publish_raw, bool)
                else 0.0
            )
            covers.setdefault(title_key, []).append((published, cover))
    return covers


def _match_xtlr_cover(
    entry: Mapping[str, Any], covers: Mapping[str, list[tuple[float, str]]]
) -> str:
    """同名活动（复刻/新一期）有多条公告时，选发布时间最接近活动开始时间的那条。"""
    if not covers:
        return ""
    name_key = _title_key(entry.get("name"))
    if not name_key:
        return ""
    options = covers.get(name_key)
    if not options:
        for candidate, items in covers.items():
            if len(name_key) < 3 or len(candidate) < 3:
                continue
            if candidate in name_key or name_key in candidate:
                options = items
                break
    if not options:
        return ""
    start_at = parse_time(entry.get("startAt")) if entry.get("startAt") else None
    if start_at is None:
        return max(options, key=lambda item: item[0])[1]
    target_ms = start_at.timestamp() * 1000
    return min(options, key=lambda item: abs(item[0] - target_ms))[1]


def _match_static_cover(entry: Mapping[str, Any]) -> str:
    code = str(entry.get("game") or "")
    name_key = _title_key(entry.get("name"))
    if not code or not name_key:
        return ""
    for game, keyword, asset in STATIC_ACTIVITY_COVERS:
        if code == game and _title_key(keyword) in name_key:
            return asset
    return ""


def static_cover_asset_path(asset: object) -> Path | None:
    text = str(asset or "").strip()
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*\.(?:jpg|png|webp)", text):
        return None
    return Path(__file__).resolve().parent / STATIC_ACTIVITY_COVER_DIR / text


def cache_static_cover_sync(
    asset: object, cache_dir: str | os.PathLike[str] | None
) -> str:
    """把随插件打包的活动图复制进本地头图缓存，返回安全文件名；失败返回空串。"""
    if cache_dir is None:
        return ""
    path = static_cover_asset_path(asset)
    if path is None or not path.is_file():
        return ""
    try:
        raw = path.read_bytes()
    except OSError:
        return ""
    if not raw or len(raw) > MAX_COVER_BYTES:
        return ""
    sniffed = _sniff_image(raw)
    if sniffed is None:
        return ""
    filename = f"{hashlib.sha1(raw).hexdigest()[:24]}.{sniffed[0]}"
    target = Path(cache_dir) / filename
    try:
        if target.is_file():
            try:
                if target.read_bytes() == raw:
                    return filename
            except OSError:
                pass
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(
            prefix=".cover.", suffix=".tmp", dir=str(target.parent)
        )
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(raw)
            os.replace(temp_name, target)
        except BaseException:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
            raise
    except OSError:
        return ""
    return filename


async def cache_static_cover(
    asset: object, cache_dir: str | os.PathLike[str] | None
) -> str:
    return await asyncio.to_thread(cache_static_cover_sync, asset, cache_dir)


# ==================== 存储 ====================


def new_store() -> dict[str, Any]:
    return {
        "version": STORE_VERSION,
        "lastSyncAt": None,
        "sync": {},
        "activities": [],
    }


def _normalize_activity(raw: object) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    key = str(raw.get("externalKey") or "").strip()
    game = str(raw.get("game") or "").strip()
    name = str(raw.get("name") or "").strip()
    end_at = parse_time(raw.get("endAt"))
    if not key or not game or not name or end_at is None:
        return None
    start_raw = raw.get("startAt")
    start_at = parse_time(start_raw) if start_raw else None
    if start_at is not None and start_at > end_at:
        start_at = None
    return {
        "externalKey": key[:120],
        "game": game[:32],
        "name": name[:MAX_ACTIVITY_NAME],
        "startAt": iso(start_at) if start_at is not None else None,
        "endAt": iso(end_at),
        "cover": activity_cover(raw.get("cover")),
        "coverFallback": bool(raw.get("coverFallback")),
        "coverCache": normalize_cover_cache(raw.get("coverCache")),
    }


def normalize_activities(raw: object) -> list[dict[str, Any]]:
    """把存储里的活动条目清洗成规范结构（丢弃缺字段或时间无法解析的脏数据）。"""
    if not isinstance(raw, (list, tuple)):
        return []
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for item in raw:
        entry = _normalize_activity(item)
        if entry is None or entry["externalKey"] in seen:
            continue
        seen.add(entry["externalKey"])
        out.append(entry)
    out.sort(key=lambda row: (row["endAt"], row["name"], row["game"]))
    return out


def load_store(data_dir: str | os.PathLike[str]) -> dict[str, Any]:
    """读取活动日历存储；不存在或损坏时回退为空存储。"""
    path = Path(data_dir) / STORE_FILENAME
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return new_store()
    if not isinstance(raw, dict):
        return new_store()
    sync_raw = raw.get("sync")
    sync: dict[str, Any] = dict(sync_raw) if isinstance(sync_raw, dict) else {}
    last_sync = str(raw.get("lastSyncAt") or sync.get("lastAt") or "") or None
    return {
        "version": STORE_VERSION,
        "lastSyncAt": last_sync,
        "sync": sync,
        "activities": normalize_activities(raw.get("activities")),
    }


def save_store(data_dir: str | os.PathLike[str], store: Mapping[str, Any]) -> None:
    """原子写入活动日历存储（先写临时文件再替换，避免中途异常留下半截 JSON）。"""
    directory = Path(data_dir)
    directory.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": STORE_VERSION,
        "lastSyncAt": store.get("lastSyncAt"),
        "sync": dict(store.get("sync") or {}),
        "activities": normalize_activities(store.get("activities")),
    }
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    fd, temp_name = tempfile.mkstemp(
        prefix=".activity_calendar.", suffix=".tmp", dir=str(directory)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.replace(temp_name, directory / STORE_FILENAME)
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise
    prune_cover_cache(directory, payload["activities"])


# ==================== 同步与合并 ====================


def _sync_message(done: list[str], failed: list[str], total: int, created: int, updated: int, removed: int) -> str:
    detail = f"已同步 {len(done)} 个游戏共 {total} 条（新增 {created}，更新 {updated}，移除过期 {removed}）"
    if failed and not done:
        text = "；".join(failed) or "没有可同步的活动源"
    elif failed:
        text = "；".join(failed) + "；" + detail
    elif done:
        text = detail
    else:
        text = "没有可同步的活动源"
    return text[:MAX_SYNC_MESSAGE]


async def sync_activities(
    games: object,
    existing: Iterable[Mapping[str, Any]],
    now: datetime,
    *,
    fetch: Fetcher | None = None,
    cache_dir: str | os.PathLike[str] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """按所选游戏同步活动：成功同步的游戏以最新列表为准，失败的游戏保留旧数据。

    返回 ``(activities, outcome)``；``activities`` 已按结束时间排序，可直接落盘。
    传入 ``cache_dir`` 时顺带下载活动头图到本地缓存并写入 ``coverCache``。
    """
    now = to_tz(now)
    selected = parse_games(games)
    old_list = normalize_activities(list(existing))
    if not selected:
        outcome = {
            "lastAt": iso(now),
            "ok": False,
            "available": True,
            "failedGames": [],
            "message": "还没有选择要同步活动的游戏",
            "created": 0,
            "updated": 0,
            "removed": 0,
            "total": len(old_list),
        }
        return old_list, outcome

    fetcher: Fetcher = fetch or fetch_sra_activities
    done: list[str] = []
    failed: list[str] = []
    fresh: dict[str, dict[str, Any]] = {}
    for code in selected:
        label = game_label(code)
        try:
            payload = await fetcher(code)
        except Exception as error:  # noqa: BLE001 - 单个游戏失败不影响其余游戏
            reason = str(error) or type(error).__name__
            failed.append(f"{label}：{reason}")
            continue
        entries = parse_sra_payload(payload, source=code, now=now)
        if not isinstance(payload, Mapping) or not isinstance(payload.get("activities"), list):
            failed.append(f"{label}：活动数据格式无法识别")
            continue
        done.append(code)
        for entry in entries:
            fresh[entry["externalKey"]] = entry

    if cache_dir is not None:
        # 明日方舟的 SRA 数据既没有单活动配图也没有版本封面，用 PRTS 活动一览补齐。
        if "ak" in done:
            ak_missing = [
                entry
                for entry in fresh.values()
                if entry["game"] == "ak" and not entry.get("cover")
            ]
            if ak_missing:
                try:
                    prts_covers = await fetch_prts_covers()
                except Exception:  # noqa: BLE001 - 配图补全失败不影响活动同步
                    prts_covers = {}
                for entry in ak_missing:
                    cover = activity_cover(_match_prts_cover(entry, prts_covers))
                    if cover:
                        entry["cover"] = cover
                        entry["coverFallback"] = False

        # 原神缺图活动优先用官方活动公告横幅，不用版本封面冒充单活动配图。
        ys_missing = [
            entry
            for entry in fresh.values()
            if entry["game"] == "ys" and not entry.get("cover")
        ]
        if ys_missing:
            try:
                ann_covers = await fetch_mihoyo_ann_covers()
            except Exception:  # noqa: BLE001 - 配图补全失败不影响活动同步
                ann_covers = {}
            for entry in ys_missing:
                cover = activity_cover(_match_title_cover(entry, ann_covers))
                if cover:
                    entry["cover"] = cover
                    entry["coverFallback"] = False

        # 星穹铁道缺图活动用 Biligame 活动一览的单活动配图补齐。
        sr_missing = [
            entry
            for entry in fresh.values()
            if entry["game"] == "sr" and not entry.get("cover")
        ]
        if sr_missing:
            try:
                bili_covers = await fetch_biligame_sr_covers()
            except Exception:  # noqa: BLE001 - 配图补全失败不影响活动同步
                bili_covers = {}
            for entry in sr_missing:
                cover = activity_cover(_match_activity_name_cover(entry, bili_covers))
                if cover:
                    entry["cover"] = cover
                    entry["coverFallback"] = False

        # 绝区零缺图活动用官方「活动说明」公告横幅补齐。
        zzz_missing = [
            entry
            for entry in fresh.values()
            if entry["game"] == "zzz" and not entry.get("cover")
        ]
        if zzz_missing:
            try:
                zzz_covers = await fetch_zzz_ann_covers()
            except Exception:  # noqa: BLE001 - 配图补全失败不影响活动同步
                zzz_covers = {}
            for entry in zzz_missing:
                cover = activity_cover(_match_title_cover(entry, zzz_covers))
                if cover:
                    entry["cover"] = cover
                    entry["coverFallback"] = False

        # 异环缺图活动用 NodWiki 活动列表中的单活动背景图补齐。
        nte_missing = [
            entry
            for entry in fresh.values()
            if entry["game"] == "nte" and not entry.get("cover")
        ]
        if nte_missing:
            try:
                nte_covers = await fetch_nte_nodwiki_covers()
            except Exception:  # noqa: BLE001 - 配图补全失败不影响活动同步
                nte_covers = {}
            for entry in nte_missing:
                cover = activity_cover(_match_activity_name_cover(entry, nte_covers))
                if cover:
                    entry["cover"] = cover
                    entry["coverFallback"] = False

        # 星塔旅人缺图活动用官方公告列表里的活动缩略图补齐。
        xtlr_missing = [
            entry
            for entry in fresh.values()
            if entry["game"] == "xtlr" and not entry.get("cover")
        ]
        if xtlr_missing:
            try:
                xtlr_covers = await fetch_xtlr_covers()
            except Exception:  # noqa: BLE001 - 配图补全失败不影响活动同步
                xtlr_covers = {}
            for entry in xtlr_missing:
                cover = activity_cover(_match_xtlr_cover(entry, xtlr_covers))
                if cover:
                    entry["cover"] = cover
                    entry["coverFallback"] = False

        # 常驻玩法 / 尚未发布公告的活动 / 动态图源不可用时，使用随插件打包的活动图。
        for entry in fresh.values():
            if entry.get("cover") or entry.get("coverCache"):
                continue
            asset = _match_static_cover(entry)
            if not asset:
                continue
            cached_static = await cache_static_cover(asset, cache_dir)
            if cached_static:
                entry["coverCache"] = normalize_cover_cache(cached_static)
                entry["coverFallback"] = False

        url_entries = [
            entry
            for entry in fresh.values()
            if entry.get("cover") and not entry.get("coverCache")
        ]
        cover_urls = sorted({entry["cover"] for entry in url_entries})
        if cover_urls:
            cached = await asyncio.gather(
                *(cache_cover(url, cache_dir) for url in cover_urls)
            )
            by_url = dict(zip(cover_urls, cached))
            for entry in url_entries:
                entry["coverCache"] = normalize_cover_cache(
                    by_url.get(entry["cover"], "")
                )

    old_by_key = {entry["externalKey"]: entry for entry in old_list}
    done_set = set(done)
    selected_set = set(selected)
    kept: dict[str, dict[str, Any]] = {}
    created = updated = removed = 0
    for key, entry in fresh.items():
        old_entry = old_by_key.get(key)
        if old_entry is None:
            created += 1
        elif (
            old_entry.get("endAt") != entry["endAt"]
            or old_entry.get("startAt") != entry["startAt"]
            or old_entry.get("name") != entry["name"]
            or old_entry.get("cover", "") != entry.get("cover", "")
            or bool(old_entry.get("coverFallback")) != bool(entry.get("coverFallback"))
            or old_entry.get("coverCache", "") != entry.get("coverCache", "")
        ):
            updated += 1
        kept[key] = entry
    for old_entry in old_list:
        code = old_entry["game"]
        key = old_entry["externalKey"]
        if code in done_set:
            if key not in kept:
                removed += 1  # 同步成功但活动已下架 / 结束超过 24 小时
        elif code in selected_set:
            kept[key] = old_entry  # 该游戏同步失败：保留旧数据
        else:
            removed += 1  # 游戏已不在同步范围

    activities = normalize_activities(list(kept.values()))
    outcome = {
        "lastAt": iso(now),
        "ok": not failed and bool(done),
        "available": True,
        "failedGames": [code for code in selected if code not in done_set],
        "message": _sync_message(done, failed, len(activities), created, updated, removed),
        "created": created,
        "updated": updated,
        "removed": removed,
        "total": len(activities),
    }
    return activities, outcome


def should_auto_sync(
    store: Mapping[str, Any],
    *,
    enabled: bool,
    games: object,
    interval_hours: object,
    now: datetime,
) -> bool:
    """自动同步是否到点：开启开关、选了游戏，且距上次同步已满一个同步间隔。"""
    if not enabled or not parse_games(games):
        return False
    sync = store.get("sync") if isinstance(store, Mapping) else None
    last_raw = None
    if isinstance(sync, Mapping):
        last_raw = sync.get("lastAt")
    if not last_raw and isinstance(store, Mapping):
        last_raw = store.get("lastSyncAt")
    last = parse_time(last_raw)
    if last is None:
        return True
    interval = timedelta(hours=clamp_interval_hours(interval_hours))
    return to_tz(now) - last >= interval


# ==================== 台账与未来 7 天时间线 ====================


def _activity_status(
    start_at: datetime | None, end_at: datetime, now: datetime
) -> tuple[str, int]:
    """返回 ``(状态, 剩余天数)``；状态取值 upcoming / ongoing / ending / ended。"""
    if now >= end_at:
        return "ended", 0
    seconds = (end_at - now).total_seconds()
    days_left = max(1, int(math.ceil(seconds / 86400)))
    if start_at is not None and now < start_at:
        return "upcoming", days_left
    if end_at - now <= timedelta(days=ENDING_SOON_DAYS):
        return "ending", days_left
    return "ongoing", days_left


def build_view(
    store: Mapping[str, Any],
    *,
    enabled: bool,
    games: object,
    interval_hours: object,
    now: datetime,
) -> dict[str, Any]:
    """组装活动日历页面所需的完整视图：设置快照、同步状态、时效台账、未来 7 天时间线。"""
    now = to_tz(now)
    selected = parse_games(games)
    selected_set = set(selected)
    raw_store = store if isinstance(store, Mapping) else new_store()
    all_activities = normalize_activities(raw_store.get("activities"))
    activities = [row for row in all_activities if row["game"] in selected_set]

    ledger: list[dict[str, Any]] = []
    summary = {"total": len(activities), "ongoing": 0, "ending": 0, "upcoming": 0, "ended": 0}
    for entry in activities:
        start_at = parse_time(entry.get("startAt")) if entry.get("startAt") else None
        end_at = parse_time(entry.get("endAt"))
        if end_at is None:
            continue
        status, days_left = _activity_status(start_at, end_at, now)
        summary[status] = int(summary.get(status, 0)) + 1
        ledger.append(
            {
                **entry,
                "gameLabel": game_label(entry["game"]),
                "status": status,
                "daysLeft": days_left,
            }
        )
    ledger.sort(
        key=lambda row: (
            _STATUS_ORDER.get(str(row["status"]), 9),
            row["endAt"],
            row["name"],
            row["game"],
        )
    )

    today = now.date()
    days: list[dict[str, Any]] = []
    buckets: dict[str, dict[str, Any]] = {}
    for offset in range(TIMELINE_DAYS):
        day = today + timedelta(days=offset)
        bucket = {
            "date": day.isoformat(),
            "weekday": day.isoweekday(),
            "isToday": offset == 0,
            "isTomorrow": offset == 1,
            "events": [],
        }
        days.append(bucket)
        buckets[day.isoformat()] = bucket
    horizon_end = datetime.combine(today + timedelta(days=TIMELINE_DAYS), time(0, 0), tzinfo=UTC8)
    for entry in activities:
        for kind, field in (("start", "startAt"), ("end", "endAt")):
            raw = entry.get(field)
            if not raw:
                continue
            at = parse_time(raw)
            if at is None or at <= now or at >= horizon_end:
                continue
            bucket = buckets.get(at.date().isoformat())
            if bucket is None:
                continue
            bucket["events"].append(
                {
                    "id": f"{entry['externalKey']}|{kind}",
                    "kind": kind,
                    "at": iso(at),
                    "time": f"{at:%H:%M}",
                    "game": entry["game"],
                    "gameLabel": game_label(entry["game"]),
                    "title": entry["name"],
                }
            )
    for bucket in days:
        bucket["events"].sort(key=lambda event: (event["at"], event["id"]))
    timeline_total = sum(len(bucket["events"]) for bucket in days)

    sync_raw = raw_store.get("sync")
    sync: Mapping[str, Any] = sync_raw if isinstance(sync_raw, Mapping) else {}
    last_at = sync.get("lastAt") or raw_store.get("lastSyncAt")
    sync_view = {
        "lastAt": str(last_at) if last_at else None,
        "ok": bool(sync.get("ok", False)),
        "available": bool(sync.get("available", True)),
        "message": str(sync.get("message") or ""),
        "created": int(sync.get("created") or 0),
        "updated": int(sync.get("updated") or 0),
        "removed": int(sync.get("removed") or 0),
        "total": int(sync.get("total") or len(activities)),
        "failedGames": list(sync.get("failedGames") or []),
    }
    return {
        "enabled": bool(enabled),
        "games": selected,
        "gamesText": ",".join(selected),
        "intervalHours": clamp_interval_hours(interval_hours),
        "gameOptions": game_options(),
        "minIntervalHours": MIN_INTERVAL_HOURS,
        "maxIntervalHours": MAX_INTERVAL_HOURS,
        "endingSoonDays": ENDING_SOON_DAYS,
        "timelineDays": TIMELINE_DAYS,
        "now": iso(now),
        "today": today.isoformat(),
        "sync": sync_view,
        "summary": summary,
        "activities": ledger,
        "timeline": {
            "start": days[0]["date"],
            "end": days[-1]["date"],
            "total": timeline_total,
            "days": days,
        },
    }


__all__ = [
    "ACTIVITY_STALE_HOURS",
    "COVER_DIR_NAME",
    "COVER_MEDIA_TYPES",
    "DEFAULT_INTERVAL_HOURS",
    "ENDING_SOON_DAYS",
    "MAX_COVER_BYTES",
    "MAX_INTERVAL_HOURS",
    "MIN_INTERVAL_HOURS",
    "PRTS_ACTIVITY_URL",
    "SRA_ACTIVITY_BASE",
    "SRA_GAMES",
    "SRA_GAME_LABELS",
    "STORE_FILENAME",
    "TIMELINE_DAYS",
    "UTC8",
    "activity_cover",
    "activity_external_key",
    "BILIGAME_SR_ACTIVITY_URL",
    "build_view",
    "cache_cover",
    "cache_cover_sync",
    "cache_static_cover",
    "cache_static_cover_sync",
    "clamp_interval_hours",
    "cover_cache_dir",
    "cover_file_path",
    "cover_media_type",
    "fetch_biligame_sr_covers",
    "fetch_biligame_sr_covers_sync",
    "fetch_mihoyo_ann_covers",
    "fetch_mihoyo_ann_covers_sync",
    "fetch_prts_covers",
    "fetch_prts_covers_sync",
    "fetch_sra_activities",
    "fetch_sra_activities_sync",
    "game_label",
    "game_options",
    "games_text",
    "iso",
    "load_store",
    "MIHOYO_ANN_LIST_URL",
    "new_store",
    "normalize_activities",
    "normalize_cover_cache",
    "parse_games",
    "parse_sra_payload",
    "parse_time",
    "prune_cover_cache",
    "save_store",
    "should_auto_sync",
    "STATIC_ACTIVITY_COVERS",
    "static_cover_asset_path",
    "sync_activities",
    "to_tz",
]