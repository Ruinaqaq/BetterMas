"""活动日历：活动源同步、时效台账与未来 7 天时间线。

从 SRA 公开活动接口（starrailassistant.top，与宿主首页 / 游戏日历同源）读取所选游戏的
活动起止时间，换算成活动台账并生成未来 7 天时间线。接口时间为北京时间、不带时区。

模块主体只依赖标准库；封面裁边 / 压缩会按需使用 Pillow（AUTO-MAS 环境自带）。
星塔旅人官方活动源由本模块直接解析官网公告（不导入宿主内部模块），官方源不可用时
回退 SRA 并记录日志。落盘、调度与路由在 plugin.py。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import html
import json
import logging
import math
import os
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Awaitable, Callable, Iterable, Mapping
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

from .notify_image_html import build_image_notification_html

UTC8 = timezone(timedelta(hours=8))
DAY = timedelta(days=1)
logger = logging.getLogger("bettermas.activity_calendar")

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
    ("ba", "蔚蓝档案"),
    ("nikki", "无限暖暖"),
    ("r1999", "重返未来1999"),
    ("azurlane", "碧蓝航线"),
)
SRA_GAME_LABELS: dict[str, str] = dict(SRA_GAMES)

SRA_TIMEOUT_SECONDS = 20
#: 活动结束超过该时长后仍未出现在最新活动列表里，就从台账中移除
ACTIVITY_STALE_HOURS = 24
#: 结束前不超过该天数的进行中活动标记为「即将结束」
ENDING_SOON_DAYS = 3
#: 未来时间线覆盖的自然日天数（含当天）
TIMELINE_DAYS = 7
#: 活动同步间隔（旧版配置兼容字段，已不再用于自动同步调度）
MIN_INTERVAL_HOURS = 1
MAX_INTERVAL_HOURS = 48
DEFAULT_INTERVAL_HOURS = 6
#: 非手动同步的缓存时间：30 分钟内不重复更新，避免任务 / 设置保存时反复抓取
AUTO_SYNC_COOLDOWN_MINUTES = 30
#: 活动通知回顾未来几天的开始 / 结束节点
NOTIFY_DAYS = 7
NOTIFY_MAX_ITEMS = 24
MAX_ACTIVITY_NAME = 80
MAX_ACTIVITY_COVER = 500
MAX_SYNC_MESSAGE = 300
#: 活动头图本地缓存目录（相对 data/bettermas）
COVER_DIR_NAME = "activity_covers"
MAX_COVER_BYTES = 5 * 1024 * 1024
#: 同步时的并发上限：同时抓取的活动源数 / 同时下载的活动封面数
GAME_FETCH_CONCURRENCY = 4
COVER_DOWNLOAD_CONCURRENCY = 6
_COVER_NAME_RE = re.compile(r"^[0-9a-f]{24}\.(?:jpg|png|webp|gif)$")
COVER_MEDIA_TYPES = {
    "jpg": "image/jpeg",
    "png": "image/png",
    "webp": "image/webp",
    "gif": "image/gif",
}
#: 明日方舟 SRA 数据不带配图且活动不全，用 PRTS 活动一览补齐并作为主数据源
PRTS_ACTIVITY_URL = "https://prts.wiki/w/%E6%B4%BB%E5%8A%A8%E4%B8%80%E8%A7%88"
PRTS_HEADERS = {"User-Agent": "AUTO-MAS"}
_PRTS_ROW = re.compile(r"<tr>(.*?)</tr>", re.S)
_PRTS_CELL = re.compile(r"<td[^>]*>(.*?)</td>", re.S)
_PRTS_NAME = re.compile(r"<a[^>]*>(.*?)</a>", re.S)
_PRTS_IMAGE = re.compile(r'src="(https://media\.prts\.wiki/[^"]+)"')
_PRTS_THUMB_WIDTH = re.compile(r"/\d+px-")
_PRTS_TAG = re.compile(r"<[^>]+>")
_PRTS_START = re.compile(r"(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2})")
_PRTS_END_TIME = re.compile(r'data-time="\d+,(\d+)"')
_PRTS_RENDER_TIME = re.compile(r'data-time="(\d+),\d+"')

#: 终末地官方活动数据（AKEData）：比 SRA 多出馈赠 / 趣味 / 预告活动，时间也更准
AKEDATA_BASE_URL = "https://data.akedata.wiki"
AKEDATA_MANIFEST_URL = AKEDATA_BASE_URL + "/manifest.json"
AKEDATA_ACTIVITY_IMAGE_PATH = (
    "/public/images/assets/beyond/dynamicassets/gameplay/ui/sprites/activity/"
)
AKEDATA_TIMEOUT_SECONDS = 30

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
_NODWIKI_SMALL = re.compile(r"<small[^>]*>(.*?)</small>", re.S | re.I)
_NODWIKI_MD_RANGE = re.compile(
    r"(\d{1,2})\s*月\s*(\d{1,2})\s*日(?:\s*(\d{1,2}):(\d{2})|(维护后))?"
    r"\s*[–\-—~至]\s*"
    r"(\d{1,2})\s*月\s*(\d{1,2})\s*日(?:\s*(\d{1,2}):(\d{2}))?"
)

#: Biligame Wiki 的 SMW 活动查询：原神 / 星穹铁道的活动一览比 SRA 完整
BILIGAME_ASK_TEMPLATE = (
    "{{#ask:[[分类:活动]]|?名称|?开始时间|?结束时间|?类型|?图"
    "|sort=开始时间|order=desc|limit=80}}"
)
BILIGAME_ACTIVITY_API = "https://wiki.biligame.com/{wiki}/api.php"
_SMW_CELL = re.compile(r'<td[^>]*class="([^"]*)"[^>]*>(.*?)</td>', re.S | re.I)
_CN_DATE_RE = re.compile(
    r"(\d{1,2})\s*(\d{1,2})月\s*(\d{4})\s*(\d{1,2}):(\d{2})"
)
_SLASH_DATE_RE = re.compile(
    r"(\d{4})[/-](\d{1,2})[/-](\d{1,2})\s*(\d{1,2}):(\d{2})"
)

#: 原神 / 星穹铁道官方公告：用于补 SRA 与 Wiki 都遗漏的版本活动，并给出准确起止时间
MIHOYO_ANN_CONTENT_SOURCES: dict[str, dict[str, Any]] = {
    "ys": {
        "list_url": MIHOYO_ANN_LIST_URL,
        "content_url": (
            "https://hk4e-api.mihoyo.com/common/hk4e_cn/announcement/api/getAnnContent"
        ),
        "params": {
            "game": "hk4e",
            "game_biz": "hk4e_cn",
            "lang": "zh-cn",
            "bundle_id": "hk4e_cn",
            "platform": "pc",
            "region": "cn_gf01",
            "level": "55",
            "uid": "100000000",
        },
    },
    "sr": {
        "list_url": (
            "https://hkrpg-api.mihoyo.com/common/hkrpg_cn/announcement/api/getAnnList"
        ),
        "content_url": (
            "https://hkrpg-api.mihoyo.com/common/hkrpg_cn/announcement/api/getAnnContent"
        ),
        "params": {
            "game": "hkrpg",
            "game_biz": "hkrpg_cn",
            "lang": "zh-cn",
            "bundle_id": "hkrpg_cn",
            "platform": "pc",
            "region": "prod_gf_cn",
            "level": "65",
            "uid": "100000000",
        },
    },
}
_ANN_TEXT_DATE_RANGE = re.compile(
    r"(?:整体)?(?:活动时间|开启时间|游玩时间|活动日期|开放时间)"
    r"[^0-9]{0,20}"
    r"(\d{4})[/-](\d{1,2})[/-](\d{1,2})\s*(\d{1,2}):(\d{2})(?::\d{2})?"
    r"[^0-9]{0,16}"
    r"(\d{4})[/-](\d{1,2})[/-](\d{1,2})\s*(\d{1,2}):(\d{2})(?::\d{2})?"
)
_ANN_EXCLUDE_WORDS = (
    "创作", "征集", "绘画", "摄影", "比赛", "赛事", "激励", "问卷", "调研",
    "访谈", "社区", "声明", "更新说明", "修复", "优化", "维护", "预下载",
    "祈愿", "跃迁", "礼包", "商城", "上架", "装扮", "时装", "米游社",
)

#: 鸣潮官方 TapTap 动态：活动预告帖带准确活动时间与官方宣传图
WW_TAPTAP_FEED_URL = "https://www.taptap.cn/app/234280/topic?type=official&page={page}"
WW_TAPTAP_PAGES = 2
_WW_TAPTAP_ANCHOR = re.compile(
    r'<a[^>]*class="[^"]*moment-article__link[^"]*"[^>]*href="/moment/(\d+)[^"]*"[^>]*>(.*?)</a>',
    re.S | re.I,
)
_WW_VERSION_STARTS: dict[str, datetime] = {
    "4.0": datetime(2026, 12, 22, 11, 0, tzinfo=UTC8),
}
_WW_UPDATE_WINDOW_RE = re.compile(
    r"(?:更新维护时间|版本维护时间|维护时间|版本更新时间|更新时间)[：:]?\s*"
    r"(\d{4})年(\d{1,2})月(\d{1,2})日\s*(\d{1,2})[:：](\d{2})"
    r"\s*[~～至\-]\s*"
    r"(\d{4})年(\d{1,2})月(\d{1,2})日\s*(\d{1,2})[:：](\d{2})",
    re.S,
)

#: 星塔旅人官方公告列表与正文（与宿主游戏日历同源，直接在本模块解析）
XTLR_NEWS_URL = "https://stellasora.yostar.cn/api/resource/news?index={index}"
XTLR_NEWS_DETAIL_URL = "https://stellasora.yostar.cn/api/resource/news/{news_id}"
XTLR_NEWS_PAGES = 6
XTLR_RECENT_WINDOW_DAYS = 14
XTLR_DETAIL_COVER_CONCURRENCY = 5
XTLR_ACTIVITY_TITLE = re.compile(
    r"^[「\[【](?P<name>[^「」\[\]【】]+)[」\]】](?P<suffix>.*)$"
)
XTLR_SKIP_TITLE = re.compile(
    r"维护|更新说明|兑换|问卷|举报|封禁|处罚|支付|充值|客服|反馈|补偿|直播|前瞻|预约|测试|下载|问题说明"
)
XTLR_TIME_SECTION = re.compile(
    r"[▌■]\s*(?:活动时间|开放时间|招募时间|活动期间|卡池时间)[：:]?\s*([^\n▌■]+)"
)
XTLR_EXACT_RANGE = re.compile(
    r"(\d{4})/(\d{2})/(\d{2})\s+(\d{2}):(\d{2})\s*[~～至\-]\s*"
    r"(\d{4})/(\d{2})/(\d{2})\s+(\d{2}):(\d{2})"
)
XTLR_MAINTENANCE_RANGE = re.compile(
    r"(\d{4})/(\d{2})/(\d{2})\s*维护结束后\s*[~～至\-]\s*"
    r"(\d{4})/(\d{2})/(\d{2})\s+(\d{2}):(\d{2})"
)
XTLR_DETAIL_IMAGE = re.compile(r'<img[^>]+src="([^"]+)"')
XTLR_KIND_RANK = {"版本活动": 0, "常驻活动": 1, "招募": 2, "活动": 3}
XTLR_PERMANENT_KEYWORDS = ("灾变防线", "创业激励基金", "猎影合围")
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
    ("sr", "异相仲裁", "sr-yixiang.jpg"),
    ("sr", "乐园交响", "sr-enen-symphony.jpg"),
    ("sr", "交错的旋律", "sr-jiaocuo-melody.jpg"),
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
    ("zzz", "戏梦不知归处", "zzz-ximeng.jpg"),
    ("nte", "环期赏令", "nte-huanqi-ling.jpg"),
    ("nte", "异象竞逐", "nte-yixiang.jpg"),
    ("nte", "昔日旧影", "nte-xiri.jpg"),
    ("nte", "环期赠礼", "nte-huanqi-gift.jpg"),
    ("nte", "零度同行", "nte-lingdu.jpg"),
    ("nte", "活力焕能", "nte-huoli.jpg"),
    ("ww", "风之所向", "ww-fengzhi.jpg"),
    ("ww", "方块对决", "ww-fangkuaiduijue.jpg"),
    ("xtlr", "紧急悬赏", "xtlr-xuanshang.jpg"),
    ("xtlr", "灾变防线", "xtlr-zaiabian.jpg"),
    ("xtlr", "巅峰巡回", "xtlr-xunhui.jpg"),
    ("nikki", "流年金颂", "nikki-liunian.jpg"),
    ("nikki", "虹彩的赠礼", "nikki-hongcai.jpg"),
    ("nikki", "奇迹之旅", "nikki-qiji.jpg"),
    ("nikki", "梦织新岁", "nikki-mengzhi.jpg"),
    ("nikki", "与繁星相逢", "nikki-fanxing.jpg"),
    ("nikki", "臻享累赠", "nikki-xufu.jpg"),
    ("nikki", "旅间收集", "nikki-lvjian.jpg"),
    ("end", "方兴！竞技大会", "end-fangxing.jpg"),
    ("end", "丰碑揭示", "end-fengbei.jpg"),
    ("end", "作战演练", "end-zuozhan.jpg"),
    ("end", "漫野探奇", "end-manye.jpg"),
    ("end", "蘑菇", "end-mogu.jpg"),
    ("end", "蜜饼是我的祈愿", "end-mibing.jpg"),
    ("end", "阵列建设", "end-zhenlie.jpg"),
    ("end", "理智补给", "end-lizhi.jpg"),
    ("end", "行军者的报到", "end-xingjun.jpg"),
    ("end", "幸运萝卜", "end-lucky.jpg"),
    ("end", "分拣吧", "end-guanli.jpg"),
)
STATIC_ACTIVITY_COVER_DIR = Path("ui") / "assets" / "activity"
# 实在找不到单活动海报时的最后兜底：当前游戏版本的官方宣传图。
GAME_VERSION_FALLBACK_COVERS = {
    "sr": "sr-version-promo.jpg",
    "azurlane": "azurlane-version-promo.jpg",
}
GENERIC_FALLBACK_COVER = "generic-fallback.jpg"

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
                "coverFallback": bool(entry.get("coverFallback")),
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


def _optimize_cover_bytes(data: bytes) -> bytes:
    """压缩过大的活动头图：本地卡片最多显示约 700px 宽，压到 960px 以内体积可降一个数量级。"""
    if not data or data[:6] in (b"GIF87a", b"GIF89a"):
        return data
    try:
        from io import BytesIO

        from PIL import Image
    except ImportError:
        return data
    try:
        with Image.open(BytesIO(data)) as image:
            width, height = image.size
            if width <= 960 and height <= 720 and len(data) <= 350 * 1024:
                return data
            image.load()
            scale = min(960 / max(width, 1), 720 / max(height, 1), 1.0)
            if scale < 1.0:
                resized = image.resize(
                    (max(1, round(width * scale)), max(1, round(height * scale))),
                    Image.LANCZOS,
                )
            else:
                resized = image.copy()
            out = BytesIO()
            is_png = data.startswith(b"\x89PNG\r\n\x1a\n")
            is_webp = data[:4] == b"RIFF" and data[8:12] == b"WEBP"
            has_alpha = False
            if is_png and resized.mode in ("RGBA", "LA"):
                alpha_low, _ = resized.getchannel("A").getextrema()
                has_alpha = alpha_low < 250
            if is_png and resized.mode in ("RGBA", "LA") and has_alpha:
                resized.save(out, "PNG", optimize=True)
            elif is_png and resized.mode == "P":
                resized.save(out, "PNG", optimize=True)
            elif is_webp:
                resized.convert("RGB").save(out, "WEBP", quality=80, method=4)
            else:
                resized.convert("RGB").save(
                    out, "JPEG", quality=82, optimize=True, progressive=True
                )
            optimized = out.getvalue()
            return optimized if 0 < len(optimized) < len(data) else data
    except Exception:  # noqa: BLE001 - 压缩失败退回原图
        return data


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


def _resolve_nodwiki_image_url(link: str, headers: Mapping[str, str]) -> str:
    """NodWiki 的 /nte-data/ 图片会 302 到静态 CDN；直接 GET 有时会被前置节点拖慢，
    先用 HEAD 拿 CDN 地址再下载，失败则回退原地址。"""
    if "nod.wiki/nte-data/images/" not in link:
        return link
    try:
        opener = urllib.request.build_opener(_NoRedirectHandler)
        request = urllib.request.Request(link, headers=dict(headers), method="HEAD")
        try:
            with opener.open(request, timeout=10) as response:
                location = response.headers.get("Location")
        except urllib.error.HTTPError as exc:
            location = exc.headers.get("Location") if exc.code in (301, 302, 303, 307, 308) else None
        if location and location.startswith("https://"):
            return location
    except (urllib.error.URLError, OSError, TimeoutError, ValueError):
        pass
    return link


def _download_bytes_via_curl(
    link: str, headers: Mapping[str, str], *, timeout: int = 25
) -> bytes:
    """部分 NodWiki 静态 CDN 在 Python urllib 下连接会卡住，用系统 curl 兜底。"""
    curl = shutil.which("curl") or shutil.which("curl.exe")
    if not curl:
        return b""
    command = [
        curl,
        "-sS",
        "-L",
        "--max-time",
        str(timeout),
        "-H",
        f"User-Agent: {headers.get('User-Agent', 'Mozilla/5.0')}",
        "-H",
        "Accept: image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
    ]
    if headers.get("Referer"):
        command.extend(["-H", f"Referer: {headers['Referer']}"])
    command.append(link)
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            timeout=timeout + 5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return b""
    if completed.returncode != 0:
        return b""
    raw = completed.stdout or b""
    if not raw or len(raw) > MAX_COVER_BYTES:
        return b""
    return raw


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
    key_source = (
        f"biligame-frame-v2:{link}" if is_biligame else f"cover-optimized-v1:{link}"
    )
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
    elif "nod.wiki" in link:
        headers["Referer"] = "https://nod.wiki/"
    elif "tapimg.com" in link or "taptap.cn" in link:
        headers["Referer"] = "https://www.taptap.cn/"
    elif is_biligame:
        headers["Referer"] = "https://wiki.biligame.com/"
    elif "gamekee.com" in link:
        headers["Referer"] = "https://www.gamekee.com/"
    elif "yostar" in link or "yo-star.com" in link:
        headers["Referer"] = "https://stellasora.yostar.cn/"
    raw = b""
    try:
        fetch_link = _resolve_nodwiki_image_url(link, headers)
        if "nod.wiki" in link or "cis3.net" in fetch_link:
            raw = _download_bytes_via_curl(fetch_link, headers)
        if not raw:
            request = urllib.request.Request(fetch_link, headers=headers)
            with urllib.request.urlopen(request, timeout=SRA_TIMEOUT_SECONDS) as response:
                raw = response.read(MAX_COVER_BYTES + 1)
    except (urllib.error.URLError, OSError, TimeoutError, ValueError):
        raw = raw if isinstance(raw, bytes) else b""
    if not raw or len(raw) > MAX_COVER_BYTES:
        return ""
    if is_biligame:
        raw = _trim_biligame_activity_frame(raw)
    raw = _optimize_cover_bytes(raw)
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


def fetch_ak_activities_sync() -> dict[str, Any]:
    """抓取 PRTS 活动一览作为明日方舟主数据源：含赠礼/复刻等 SRA 漏掉的活动与配对宣传图。"""
    request = urllib.request.Request(PRTS_ACTIVITY_URL, headers=PRTS_HEADERS)
    with urllib.request.urlopen(request, timeout=SRA_TIMEOUT_SECONDS) as response:
        page = response.read(8 * 1024 * 1024).decode("utf-8", errors="replace")
    now = datetime.now(UTC8)
    horizon = now - timedelta(hours=ACTIVITY_STALE_HOURS)
    render_match = _PRTS_RENDER_TIME.search(page)
    render_seconds = int(render_match.group(1)) if render_match else 0
    activities: list[dict[str, Any]] = []
    for row in _PRTS_ROW.findall(page):
        end_match = _PRTS_END_TIME.search(row)
        cells = _PRTS_CELL.findall(row)
        if end_match is None or len(cells) < 3:
            continue
        end_ts = int(end_match.group(1))
        if render_seconds and abs(end_ts - render_seconds) <= 60:
            continue
        end_at = datetime.fromtimestamp(end_ts, UTC8)
        if end_at <= horizon:
            continue
        start_match = _PRTS_START.search(_prts_text(cells[0]))
        name_match = _PRTS_NAME.search(cells[1])
        if start_match is None or name_match is None:
            continue
        name = _prts_text(name_match.group(1))
        if not name:
            continue
        year, month, day, hour, minute = (int(value) for value in start_match.groups())
        start_at = datetime(year, month, day, hour, minute, tzinfo=UTC8)
        if end_at <= start_at:
            continue
        cover_match = _PRTS_IMAGE.search(row)
        cover = ""
        if cover_match is not None:
            cover = activity_cover(
                _PRTS_THUMB_WIDTH.sub("/1300px-", cover_match.group(1))
            )
        activities.append(
            {
                "name": name,
                "kind": _prts_text(cells[2]),
                "startTime": iso(start_at),
                "endTime": iso(end_at),
                "cover": cover,
            }
        )
    activities.sort(key=lambda item: item["startTime"])
    return {"activities": activities}


def _fetch_json_sync(
    url: str, *, timeout: int = AKEDATA_TIMEOUT_SECONDS
) -> Mapping[str, Any]:
    request = urllib.request.Request(
        url, headers={"Accept": "application/json,text/plain,*/*", "User-Agent": "AutoMas-BetterMas-ActivityCalendar"}
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = json.loads(response.read(16 * 1024 * 1024).decode("utf-8", errors="replace"))
    if not isinstance(payload, Mapping):
        raise ValueError("活动数据格式无法识别")
    return payload


def fetch_end_ake_activities_sync() -> dict[str, Any]:
    """从终末地 AKEData 读取活动表：SRA 缺少的馈赠/趣味活动在这里都有。"""
    manifest = _fetch_json_sync(AKEDATA_MANIFEST_URL)
    versions = manifest.get("versions")
    if not isinstance(versions, list) or not versions:
        raise ValueError("AKEData manifest 缺少版本列表")
    latest = str(manifest.get("latest") or "")
    version = next(
        (item for item in versions if isinstance(item, Mapping) and str(item.get("id")) == latest),
        versions[-1],
    )
    if not isinstance(version, Mapping):
        raise ValueError("AKEData 版本信息无法识别")
    table_path = str(version.get("tableCfgPath") or "").strip("/")
    base = f"{AKEDATA_BASE_URL}/{table_path}"
    activities_table = _fetch_json_sync(f"{base}/ActivityTable.json")
    time_table = _fetch_json_sync(f"{base}/TimeRangeTable.json")
    text_table = _fetch_json_sync(f"{base}/I18nTextTable_CN.json")

    def resolve_text(ref: object) -> str:
        if isinstance(ref, Mapping):
            ref = ref.get("id")
        if ref is None:
            return ""
        return str(text_table.get(str(ref)) or "").strip()

    now = datetime.now(UTC8)
    horizon = now - timedelta(hours=ACTIVITY_STALE_HOURS)
    seen: set[tuple[str, str]] = set()
    activities: list[dict[str, Any]] = []
    for activity in activities_table.values():
        if not isinstance(activity, Mapping):
            continue
        name = resolve_text(activity.get("name"))
        if not name:
            continue
        time_id = activity.get("timeId")
        time_node = time_table.get(str(time_id)) if time_id is not None else None
        ranges = time_node.get("timeRangeList") if isinstance(time_node, Mapping) else None
        if not isinstance(ranges, list):
            continue
        tab_img = str(activity.get("tabImg") or "").strip()
        cover_url = ""
        if tab_img and not _match_static_cover({"game": "end", "name": name}):
            cover_url = (
                AKEDATA_BASE_URL
                + AKEDATA_ACTIVITY_IMAGE_PATH
                + urllib.parse.quote(tab_img, safe="")
                + ".png"
            )
        # timeRangeList 头一条是国服时间，其余是其他时区的重复项，只取第一条避免重复活动
        item = ranges[0] if ranges else None
        if not isinstance(item, Mapping):
            continue
        start_at = parse_time(item.get("openTime"))
        end_at = parse_time(item.get("closeTime"))
        if start_at is None or end_at is None or end_at <= start_at:
            continue
        if end_at <= horizon:
            continue
        key = (name, iso(start_at))
        if key in seen:
            continue
        seen.add(key)
        activities.append(
            {
                "name": name,
                "kind": "活动",
                "startTime": iso(start_at),
                "endTime": iso(end_at),
                "cover": cover_url,
            }
        )
    activities.sort(key=lambda item: item["startTime"])
    if not activities:
        raise ValueError("AKEData 没有可用活动")
    return {"activities": activities}


def _xtlr_at(year: str, month: str, day: str, hour: str, minute: str) -> datetime:
    return datetime(
        int(year), int(month), int(day), int(hour), int(minute), tzinfo=UTC8
    )


def _xtlr_parse_open_time(text: str) -> tuple[datetime, datetime] | None:
    """从星塔旅人官网公告正文读取开放时间（仅支持官方使用的两种写法）。"""
    exact = XTLR_EXACT_RANGE.search(text)
    if exact is not None:
        return _xtlr_at(*exact.groups()[:5]), _xtlr_at(*exact.groups()[5:])
    maintenance = XTLR_MAINTENANCE_RANGE.search(text)
    if maintenance is not None:
        year, month, day = maintenance.groups()[:3]
        return _xtlr_at(year, month, day, "0", "0"), _xtlr_at(*maintenance.groups()[3:])
    return None


def _xtlr_kind(title: str, suffix: str) -> str:
    if any(keyword in title for keyword in XTLR_PERMANENT_KEYWORDS):
        return "常驻活动"
    if "招募" in suffix:
        return "招募"
    if "一览" in suffix:
        return "版本活动"
    return "活动"


def _parse_xtlr_activities(
    rows: Iterable[Mapping[str, Any]], now: datetime
) -> list[dict[str, Any]]:
    """解析星塔旅人官网公告列表，返回与其它活动源一致的条目（按开始时间升序）。"""
    horizon = now - timedelta(days=XTLR_RECENT_WINDOW_DAYS)
    picked: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        title = str(row.get("title") or "").strip()
        matched = XTLR_ACTIVITY_TITLE.match(title)
        if matched is None or XTLR_SKIP_TITLE.search(title):
            continue
        text = f"{row.get('description') or ''}\n{title}"
        section = XTLR_TIME_SECTION.search(text)
        window = _xtlr_parse_open_time(section.group(1) if section is not None else text)
        if window is None:
            continue
        start, end = window
        if end <= start or end < horizon:
            continue
        name = matched.group("name").strip()
        if not name:
            continue
        kind = _xtlr_kind(name, matched.group(2))
        existing = picked.get(name)
        if existing is not None:
            existing_rank = XTLR_KIND_RANK.get(str(existing.get("kind") or ""), 9)
            new_rank = XTLR_KIND_RANK.get(kind, 9)
            if existing_rank < new_rank:
                continue
            existing_end = parse_time(existing.get("endTime"))
            if existing_rank == new_rank and existing_end is not None and existing_end >= end:
                continue
        picked[name] = {
            "name": name,
            "kind": kind,
            "startTime": iso(start),
            "endTime": iso(end),
            "cover": activity_cover(row.get("thumbnail")),
            "url": str(row.get("link") or ""),
            "description": re.sub(r"\s+", " ", str(row.get("description") or "")).strip()[:80],
            "_newsId": row.get("id"),
        }
    return sorted(picked.values(), key=lambda item: item["startTime"])


def _fetch_xtlr_detail_cover_sync(news_id: object) -> str:
    """取官网公告正文里的第一张图作为活动主视觉；失败返回空串。"""
    if not news_id:
        return ""
    url = XTLR_NEWS_DETAIL_URL.format(news_id=news_id)
    try:
        request = urllib.request.Request(url, headers=XTLR_HEADERS)
        with urllib.request.urlopen(request, timeout=SRA_TIMEOUT_SECONDS) as response:
            raw = response.read(4 * 1024 * 1024)
        payload = json.loads(raw.decode("utf-8", errors="replace"))
        data = payload.get("data") if isinstance(payload, Mapping) else None
        news = data.get("news") if isinstance(data, Mapping) else None
        content = news.get("content") if isinstance(news, Mapping) else ""
        matched = XTLR_DETAIL_IMAGE.search(str(content or ""))
        if matched is None:
            return ""
        return activity_cover(urljoin("https://stellasora.yostar.cn/", html.unescape(matched.group(1))))
    except Exception as exc:  # noqa: BLE001 - 单条详情失败保留列表缩略图
        logger.debug("bettermas: 取星塔旅人公告详情封面失败(%s): %s", news_id, exc)
        return ""


async def _fill_xtlr_detail_covers(activities: list[dict[str, Any]]) -> None:
    semaphore = asyncio.Semaphore(XTLR_DETAIL_COVER_CONCURRENCY)

    async def fill(item: dict[str, Any]) -> None:
        news_id = item.pop("_newsId", None)
        if not news_id:
            return
        async with semaphore:
            cover = await asyncio.to_thread(_fetch_xtlr_detail_cover_sync, news_id)
        if cover:
            item["cover"] = cover

    await asyncio.gather(*(fill(item) for item in activities))


async def fetch_xtlr_official_activities() -> dict[str, Any]:
    """直接解析星塔旅人官网公告（含活动时间与主视觉封面），失败时由调用方回退 SRA。"""
    pages = await asyncio.gather(
        *(
            asyncio.to_thread(_fetch_xtlr_news_page_sync, index)
            for index in range(1, XTLR_NEWS_PAGES + 1)
        )
    )
    rows = [item for page in pages for item in page]
    if not rows:
        raise ValueError("星塔旅人官方活动列表暂不可用")
    activities = _parse_xtlr_activities(rows, datetime.now(UTC8))
    if not activities:
        raise ValueError("星塔旅人官方活动数据为空")
    await _fill_xtlr_detail_covers(activities)
    return {"activities": activities}


def _strip_html_text(fragment: object) -> str:
    text = html.unescape(str(fragment or ""))
    text = re.sub(r"<(?:br|/p|/div|/li)[^>]*>", " ", text, flags=re.I)
    text = _NODWIKI_TAG.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()


def _parse_activity_time_text(text: object) -> datetime | None:
    clean = _NODWIKI_TAG.sub("", html.unescape(str(text or ""))).strip()
    match = _CN_DATE_RE.search(clean)
    if match is not None:
        day, month, year, hour, minute = (int(value) for value in match.groups())
        try:
            return datetime(year, month, day, hour, minute, tzinfo=UTC8)
        except ValueError:
            return None
    match = _SLASH_DATE_RE.search(clean)
    if match is not None:
        year, month, day, hour, minute = (int(value) for value in match.groups())
        try:
            return datetime(year, month, day, hour, minute, tzinfo=UTC8)
        except ValueError:
            return None
    return None


def fetch_biligame_activities_sync(wiki: str) -> dict[str, Any]:
    """通过 Biligame Wiki 的 SMW 查询读取活动一览（原神 / 星穹铁道）。"""
    payload_data = urllib.parse.urlencode(
        {
            "action": "parse",
            "format": "json",
            "contentmodel": "wikitext",
            "prop": "text",
            "text": BILIGAME_ASK_TEMPLATE,
        }
    ).encode("utf-8")
    headers = dict(BILIGAME_HEADERS)
    headers["Referer"] = f"https://wiki.biligame.com/{wiki}/"
    request = urllib.request.Request(
        BILIGAME_ACTIVITY_API.format(wiki=wiki), data=payload_data, headers=headers
    )
    with urllib.request.urlopen(request, timeout=SRA_TIMEOUT_SECONDS) as response:
        payload = json.loads(response.read(4 * 1024 * 1024).decode("utf-8", errors="replace"))
    text = (
        payload.get("parse", {}).get("text", {}).get("*", "")
        if isinstance(payload, Mapping)
        else ""
    )
    activities: list[dict[str, Any]] = []
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", str(text), re.S | re.I):
        cells: dict[str, str] = {}
        for classes, content in _SMW_CELL.findall(row):
            key = classes.split()[0] if classes.split() else ""
            if key:
                cells[key] = _strip_html_text(content)
        name = cells.get("名称", "").strip()
        if not name:
            continue
        start_at = _parse_activity_time_text(cells.get("开始时间"))
        end_at = _parse_activity_time_text(cells.get("结束时间"))
        if start_at is None or end_at is None or end_at <= start_at:
            continue
        activities.append(
            {
                "name": name,
                "kind": cells.get("类型") or "活动",
                "startTime": iso(start_at),
                "endTime": iso(end_at),
                "cover": "",
            }
        )
    if not activities:
        raise ValueError("Biligame 活动一览没有可用数据")
    activities.sort(key=lambda item: item["startTime"])
    return {"activities": activities}


def _mihoyo_announcement_is_activity(code: str, title: str) -> bool:
    if not title or "「" not in title or "」" not in title:
        return False
    if any(word in title for word in _ANN_EXCLUDE_WORDS):
        return False
    if code == "ys":
        return "」活动" in title
    if code == "sr":
        return "」活动" in title or "」：" in title or "活动" in title
    return "活动" in title


def _mihoyo_announcement_name(title: str) -> str:
    match = re.search(r"「([^」]{1,48})」", title)
    return match.group(1).strip() if match is not None else ""


def _mihoyo_announcement_time_range(text: str) -> tuple[datetime, datetime] | None:
    match = _ANN_TEXT_DATE_RANGE.search(text)
    if match is None:
        return None
    values = [int(value) for value in match.groups()]
    try:
        start_at = datetime(*values[:5], tzinfo=UTC8)
        end_at = datetime(*values[5:], tzinfo=UTC8)
    except ValueError:
        return None
    if end_at <= start_at:
        return None
    return start_at, end_at


def fetch_mihoyo_ann_activities_sync(code: str) -> dict[str, Any]:
    """从原神 / 星穹铁道官方公告补全活动：活动标题 + 正文中的活动起止时间 + 公告横幅。"""
    source = MIHOYO_ANN_CONTENT_SOURCES.get(code)
    if not isinstance(source, Mapping):
        raise ValueError("未知的官方公告来源")
    params = source["params"]
    headers = {
        "Accept": "application/json",
        "User-Agent": "AutoMas-BetterMas-ActivityCalendar",
    }
    list_url = str(source["list_url"])
    if "?" not in list_url:
        list_url = list_url + "?" + urllib.parse.urlencode(params)
    with urllib.request.urlopen(
        urllib.request.Request(list_url, headers=headers), timeout=SRA_TIMEOUT_SECONDS
    ) as response:
        list_payload = json.loads(response.read(4 * 1024 * 1024).decode("utf-8", errors="replace"))
    banners: dict[str, str] = {}
    groups = list_payload.get("data", {}).get("list", []) if isinstance(list_payload, Mapping) else []
    if isinstance(groups, list):
        for group in groups:
            if not isinstance(group, Mapping):
                continue
            for item in group.get("list", []) or []:
                if not isinstance(item, Mapping):
                    continue
                cover = activity_cover(item.get("banner"))
                if cover and item.get("ann_id") is not None:
                    banners[str(item.get("ann_id"))] = cover
    content_url = str(source["content_url"]) + "?" + urllib.parse.urlencode(params)
    with urllib.request.urlopen(
        urllib.request.Request(content_url, headers=headers), timeout=SRA_TIMEOUT_SECONDS
    ) as response:
        content_payload = json.loads(
            response.read(8 * 1024 * 1024).decode("utf-8", errors="replace")
        )
    entries = (
        content_payload.get("data", {}).get("list", [])
        if isinstance(content_payload, Mapping)
        else []
    )
    activities: list[dict[str, Any]] = []
    for item in entries or []:
        if not isinstance(item, Mapping):
            continue
        title = _strip_html_text(item.get("title"))
        if not _mihoyo_announcement_is_activity(code, title):
            continue
        name = _mihoyo_announcement_name(title)
        if not name:
            continue
        time_range = _mihoyo_announcement_time_range(_strip_html_text(item.get("content")))
        if time_range is None:
            continue
        start_at, end_at = time_range
        activities.append(
            {
                "name": name,
                "kind": "活动",
                "startTime": iso(start_at),
                "endTime": iso(end_at),
                "cover": banners.get(str(item.get("ann_id")), ""),
            }
        )
    return {"activities": activities}


def _parse_month_day_dt(
    month: int, day: int, hour: int, minute: int, now: datetime
) -> datetime:
    year = now.year
    try:
        candidate = datetime(year, month, day, hour, minute, tzinfo=UTC8)
    except ValueError:
        candidate = datetime(year, month, min(day, 28), hour, minute, tzinfo=UTC8)
    if candidate < now - timedelta(days=180):
        candidate = candidate.replace(year=year + 1)
    return candidate


def fetch_nte_nodwiki_activities_sync() -> dict[str, Any]:
    """从 NodWiki 异环活动列表读取进行中与即将开放的活动：包含 SRA 漏掉的礼遇/探索/赛事活动。"""
    headers = {
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Referer": "https://nod.wiki/",
        "User-Agent": BILIGAME_HEADERS["User-Agent"],
    }
    request = urllib.request.Request(NTE_NODWIKI_EVENTS_URL, headers=headers)
    with urllib.request.urlopen(request, timeout=SRA_TIMEOUT_SECONDS) as response:
        page = response.read(4 * 1024 * 1024).decode("utf-8", errors="replace")
    now = datetime.now(UTC8)
    activities: list[dict[str, Any]] = []
    for card in _NODWIKI_CARD.findall(page):
        title_match = _NODWIKI_TITLE.search(card)
        small_match = _NODWIKI_SMALL.search(card)
        if title_match is None or small_match is None:
            continue
        name = html.unescape(_NODWIKI_TAG.sub("", title_match.group(1))).strip()
        label = _strip_html_text(small_match.group(1))
        range_match = _NODWIKI_MD_RANGE.search(label)
        if not name or range_match is None:
            continue
        (
            start_month,
            start_day,
            start_hour,
            start_minute,
            maintenance,
            end_month,
            end_day,
            end_hour,
            end_minute,
        ) = range_match.groups()
        start_at = _parse_month_day_dt(
            int(start_month),
            int(start_day),
            int(start_hour) if start_hour else 11,
            int(start_minute) if start_minute else 0,
            now,
        )
        end_at = _parse_month_day_dt(
            int(end_month),
            int(end_day),
            int(end_hour) if end_hour else 5,
            int(end_minute) if end_minute else 59,
            now,
        )
        if end_at <= start_at:
            end_at = end_at.replace(year=end_at.year + 1)
        if end_at <= start_at:
            continue
        image_match = _NODWIKI_CI.search(card)
        cover = ""
        if image_match is not None:
            path = html.unescape(image_match.group(1)).strip()
            if path:
                cover = activity_cover(urljoin(NTE_NODWIKI_EVENTS_URL, path))
        activities.append(
            {
                "name": name,
                "kind": "活动",
                "startTime": iso(start_at),
                "endTime": iso(end_at),
                "cover": cover,
            }
        )
    if not activities:
        raise ValueError("NodWiki 活动列表没有可用数据")
    activities.sort(key=lambda item: item["startTime"])
    return {"activities": activities}


_WW_DATE_RE = re.compile(
    r"(\d{4})[年/\-](\d{1,2})[月/\-](\d{1,2})日?\s*(\d{1,2}):(\d{2})"
)


def _parse_ww_version_starts(page: str) -> dict[str, datetime]:
    """从 TapTap 官方动态的版本内容说明里解析版本更新完成时间（维护窗口结束时刻）。"""
    starts: dict[str, datetime] = {}
    for anchor in _WW_TAPTAP_ANCHOR.finditer(page):
        body = anchor.group(2)
        title_match = re.search(r'itemprop="name"[^>]*>(.*?)</span>', body, re.S | re.I)
        if title_match is None:
            continue
        title = html.unescape(_NODWIKI_TAG.sub("", title_match.group(1))).strip()
        text = f"{title}\n{_strip_html_text(body)}"
        version_match = re.search(r"(\d+\.\d+)\s*版本", text)
        window_match = _WW_UPDATE_WINDOW_RE.search(text)
        if version_match is None or window_match is None:
            continue
        try:
            start_at = _xtlr_at(*window_match.groups()[5:10])
        except ValueError:
            continue
        version = version_match.group(1)
        if version not in starts or start_at < starts[version]:
            starts[version] = start_at
    return starts


def _parse_ww_taptap_page(
    page: str,
    now: datetime,
    version_starts: Mapping[str, datetime] | None = None,
) -> list[dict[str, Any]]:
    """解析单页鸣潮 TapTap 官方动态；无法确定开始时间的预告直接跳过。"""
    known_starts = version_starts if version_starts is not None else _WW_VERSION_STARTS
    activities: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    anchors = list(_WW_TAPTAP_ANCHOR.finditer(page))
    for index, anchor in enumerate(anchors):
        body = anchor.group(2)
        title_match = re.search(
            r'itemprop="name"[^>]*>(.*?)</span>', body, re.S | re.I
        )
        if title_match is None:
            continue
        title = html.unescape(_NODWIKI_TAG.sub("", title_match.group(1))).strip()
        if not any(word in title for word in ("活动预告", "活动说明", "即将开启")):
            continue
        text = _strip_html_text(body)
        time_marker = text.find("活动时间")
        if time_marker < 0:
            continue
        name_match = re.search(r"[<＜《「]([^>＞》」]+)[>＞》」]", title)
        if name_match is None:
            continue
        name = name_match.group(1).strip()
        if not name or name in seen_names:
            continue
        window = text[time_marker : time_marker + 180]
        dates = _WW_DATE_RE.findall(window)
        parsed_dates: list[datetime] = []
        for year, month, day, hour, minute in dates:
            try:
                parsed_dates.append(
                    datetime(int(year), int(month), int(day), int(hour), int(minute), tzinfo=UTC8)
                )
            except ValueError:
                continue
        start_at: datetime | None = None
        end_at: datetime | None = None
        if len(parsed_dates) >= 2:
            start_at, end_at = parsed_dates[0], parsed_dates[1]
        elif parsed_dates:
            end_at = parsed_dates[0]
            version_match = re.search(r"(\d+\.\d+)\s*版本更新后", window)
            if version_match is not None:
                start_at = known_starts.get(version_match.group(1))
            if start_at is None:
                # 未知版本不再用当前时间猜测，避免静默写错开始时间 / 倒计时。
                logger.warning(
                    "bettermas: 鸣潮 TapTap 活动预告无法确定开始时间，已跳过：%s（%s）",
                    name,
                    version_match.group(1) if version_match is not None else "未标注版本",
                )
                continue
        if start_at is None or end_at is None or end_at <= start_at:
            continue
        tail_end = anchors[index + 1].start() if index + 1 < len(anchors) else len(page)
        tail = page[anchor.end() : tail_end]
        cover = ""
        for src in re.findall(r'<img[^>]+src="(https://img2-tc\.tapimg\.com/[^"]+)"', tail):
            candidate = html.unescape(src)
            if candidate.lower().endswith(".gif"):
                continue
            cover = activity_cover(candidate)
            if cover:
                break
        seen_names.add(name)
        activities.append(
            {
                "name": name,
                "kind": "活动",
                "startTime": iso(start_at),
                "endTime": iso(end_at),
                "cover": cover,
            }
        )
    return activities


def fetch_ww_taptap_activities_sync() -> dict[str, Any]:
    """从鸣潮官方 TapTap 账号动态读取活动预告：取活动名、活动时间与首张官方配图。"""
    headers = {
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "User-Agent": BILIGAME_HEADERS["User-Agent"],
    }
    now = datetime.now(UTC8)
    activities: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    pages: list[str] = []
    for page_no in range(1, WW_TAPTAP_PAGES + 1):
        url = WW_TAPTAP_FEED_URL.format(page=page_no)
        try:
            request = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(request, timeout=SRA_TIMEOUT_SECONDS) as response:
                pages.append(response.read(4 * 1024 * 1024).decode("utf-8", errors="replace"))
        except (urllib.error.URLError, OSError, TimeoutError, ValueError):
            continue
    version_starts = dict(_WW_VERSION_STARTS)
    for page in pages:
        version_starts.update(_parse_ww_version_starts(page))
    for page in pages:
        for item in _parse_ww_taptap_page(page, now, version_starts):
            name = item["name"]
            if name in seen_names:
                continue
            seen_names.add(name)
            activities.append(item)
    return {"activities": activities}


def _activities_overlap(
    first: Mapping[str, Any], second: Mapping[str, Any]
) -> bool:
    start_a = parse_time(first.get("startTime"))
    end_a = parse_time(first.get("endTime"))
    start_b = parse_time(second.get("startTime"))
    end_b = parse_time(second.get("endTime"))
    if end_a is None or end_b is None:
        return True
    if start_a is None:
        start_a = end_a
    if start_b is None:
        start_b = end_b
    return min(end_a, end_b) > max(start_a, start_b) - timedelta(days=2)


def _find_same_activity(
    activities: list[dict[str, Any]], candidate: Mapping[str, Any]
) -> int:
    cand_key = _title_key(candidate.get("name"))
    if not cand_key:
        return -1
    for index, existing in enumerate(activities):
        other_key = _title_key(existing.get("name"))
        if not other_key:
            continue
        if cand_key == other_key:
            return index
        if len(cand_key) >= 4 and len(other_key) >= 4 and (
            cand_key in other_key or other_key in cand_key
        ):
            if _activities_overlap(existing, candidate):
                return index
    return -1


def _merge_source_activities(
    *batches: tuple[list[dict[str, Any]], int],
) -> list[dict[str, Any]]:
    """合并多个活动源并去重：同活动优先保留优先级高（更权威）的来源。"""
    merged: list[dict[str, Any]] = []
    for items, priority in batches:
        for raw in items or []:
            if not isinstance(raw, Mapping):
                continue
            candidate = dict(raw)
            candidate["_priority"] = priority
            index = _find_same_activity(merged, candidate)
            if index < 0:
                merged.append(candidate)
                continue
            existing = merged[index]
            existing_priority = int(existing.get("_priority") or 0)
            if priority > existing_priority:
                merged[index] = candidate
            elif priority == existing_priority:
                existing_end = parse_time(existing.get("endTime"))
                candidate_end = parse_time(candidate.get("endTime"))
                if candidate_end is not None and (
                    existing_end is None or candidate_end > existing_end
                ):
                    merged[index] = candidate
                elif candidate.get("cover") and not existing.get("cover"):
                    merged[index] = candidate
            elif candidate.get("cover") and not existing.get("cover"):
                existing["cover"] = candidate["cover"]
    return [
        {key: value for key, value in item.items() if key != "_priority"}
        for item in merged
    ]


# ==================== 蔚蓝档案 / 无限暖暖 / 重返未来1999 / 碧蓝航线 ====================

def _sra_simple_activities(
    payload: object, *, now: datetime
) -> list[dict[str, Any]]:
    """把 SRA 原始 JSON 转成各源通用的活动条目（供多源合并使用）。"""
    if not isinstance(payload, Mapping):
        return []
    items = payload.get("activities")
    if not isinstance(items, list):
        return []
    horizon = to_tz(now) - timedelta(hours=ACTIVITY_STALE_HOURS)
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for item in items:
        if not isinstance(item, Mapping):
            continue
        name = str(item.get("name") or "").strip()
        start_at = parse_time(item.get("startTime"))
        end_at = parse_time(item.get("endTime"))
        if not name or end_at is None or end_at < horizon:
            continue
        if start_at is not None and start_at > end_at:
            start_at = None
        dedupe_key = (name, iso(start_at) if start_at else iso(end_at))
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        out.append(
            {
                "name": name[:MAX_ACTIVITY_NAME],
                "kind": str(item.get("kind") or "").strip(),
                "startTime": iso(start_at) if start_at else iso(end_at),
                "endTime": iso(end_at),
                "cover": activity_cover(item.get("cover")),
            }
        )
    return out


# ---- 蔚蓝档案：GameKee 活动接口（带 GameKee 配图），失败回退 SRA 国服 ----

BA_GAMEKEE_ACTIVITY_URL = "https://www.gamekee.com/v1/activity/page-list"
BA_GAMEKEE_HEADERS = {
    "game-alias": "ba",
    "Accept": "application/json, text/plain, */*",
    "User-Agent": BILIGAME_HEADERS["User-Agent"],
    "Referer": "https://www.gamekee.com/ba/huodong/16",
}


def _epoch_to_datetime(value: object) -> datetime | None:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if number <= 0:
        return None
    if number > 1e12:
        number /= 1000.0
    try:
        return datetime.fromtimestamp(number, UTC8)
    except (OverflowError, OSError, ValueError):
        return None


def fetch_ba_activities_sync(now: datetime | None = None) -> dict[str, Any]:
    """蔚蓝档案国服：读取 GameKee 活动列表（含总力/多倍/活动分类与封面）。"""
    now = to_tz(now) if now is not None else datetime.now(UTC8)
    params = {
        "serverId": 16,
        "page_no": 1,
        "limit": 100,
        "status": 0,
        "importance": 0,
        "sort": -1,
        "keyword": "",
    }
    request = urllib.request.Request(
        f"{BA_GAMEKEE_ACTIVITY_URL}?{urllib.parse.urlencode(params)}",
        headers=BA_GAMEKEE_HEADERS,
    )
    with urllib.request.urlopen(request, timeout=SRA_TIMEOUT_SECONDS) as response:
        payload = json.loads(response.read(4 * 1024 * 1024).decode("utf-8", errors="replace"))
    rows = payload.get("data") if isinstance(payload, Mapping) else None
    if not isinstance(rows, list):
        raise ValueError("GameKee 蔚蓝档案活动接口返回格式异常")
    horizon = now - timedelta(hours=ACTIVITY_STALE_HOURS)
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for item in rows:
        if not isinstance(item, Mapping):
            continue
        title = html.unescape(str(item.get("title") or ""))
        title = re.sub(r"[\ufeff\u200b-\u200d\u2060]", "", title).strip()
        start_at = _epoch_to_datetime(item.get("begin_at"))
        end_at = _epoch_to_datetime(item.get("end_at"))
        if not title or start_at is None or end_at is None:
            continue
        if end_at < horizon or end_at <= start_at:
            continue
        key = (title, iso(start_at))
        if key in seen:
            continue
        seen.add(key)
        picture = str(item.get("picture") or "").strip()
        if picture.startswith("//"):
            picture = "https:" + picture
        out.append(
            {
                "name": title[:MAX_ACTIVITY_NAME],
                "kind": str(item.get("activity_kind_name") or "").strip(),
                "startTime": iso(start_at),
                "endTime": iso(end_at),
                "cover": activity_cover(picture),
            }
        )
    out.sort(key=lambda entry: (entry["startTime"], entry["name"]))
    if not out:
        raise ValueError("GameKee 蔚蓝档案没有可用活动")
    return {"activities": out}


# ---- 无限暖暖：SRA 活动时刻表 + TapTap 官方活动帖（配图 / 新活动 / 修正期数） ----

NIKKI_SRA_CODE = "infinitynikki"
NIKKI_TAPTAP_FEED_URL = "https://www.taptap.cn/forum/g406374?type=official&page={page}"
NIKKI_TAPTAP_PAGES = 6
_NIKKI_HEADING_RE = re.compile(r"^[^「」]{0,8}「([^「」]{2,24})」(?!.{0,2}版本)")
_NIKKI_RANGE_RE = re.compile(
    r"(?:(\d{4})年)?(\d{1,2})月(\d{1,2})日\s*"
    r"(?:(\d{1,2}):(\d{2})|(?:版本)?更新后)?\s*"
    r"[—\-~至]+\s*"
    r"(?:(\d{4})年)?(\d{1,2})月(\d{1,2})日\s*"
    r"(?:(\d{1,2}):(\d{2}))?"
)


def _now_cn_datetime(
    year: str | None,
    month: str,
    day: str,
    hour: int,
    minute: int,
    *,
    reference: datetime,
    roll_forward: bool = True,
) -> datetime | None:
    try:
        y = int(year) if year else reference.year
        dt = datetime(y, int(month), int(day), hour, minute, tzinfo=UTC8)
    except ValueError:
        return None
    if not year and roll_forward:
        if dt < reference - timedelta(days=180):
            try:
                dt = dt.replace(year=dt.year + 1)
            except ValueError:
                return None
    return dt


def _nikki_time_range(
    text: str, *, reference: datetime, now: datetime
) -> tuple[datetime, datetime] | None:
    match = _NIKKI_RANGE_RE.search(text or "")
    if match is None:
        return None
    (
        y1,
        m1,
        d1,
        h1,
        mi1,
        y2,
        m2,
        d2,
        h2,
        mi2,
    ) = match.groups()
    start_hour = int(h1) if h1 else (11 if "更新后" in match.group(0) else 5)
    start_minute = int(mi1) if mi1 else 0
    end_hour = int(h2) if h2 else 4
    end_minute = int(mi2) if mi2 else 59
    start_at = _now_cn_datetime(
        y1, m1, d1, start_hour, start_minute, reference=reference
    )
    if start_at is None:
        return None
    end_ref = start_at
    end_at = _now_cn_datetime(
        y2, m2, d2, end_hour, end_minute, reference=end_ref, roll_forward=False
    )
    if end_at is None:
        return None
    if not y2 and end_at < start_at:
        try:
            end_at = end_at.replace(year=end_at.year + 1)
        except ValueError:
            return None
    if end_at <= start_at or end_at < now - timedelta(hours=ACTIVITY_STALE_HOURS):
        return None
    return start_at, end_at


def _tap_rich_rows(raw_html: str) -> list[dict[str, Any]]:
    """提取 TapTap 帖子正文的富文本行，按顺序保留文本与配图。"""
    marker = raw_html.find("tap-rich-content__row")
    if marker < 0:
        return []
    segment = raw_html[max(0, marker - 200) : marker + 200_000]
    rows: list[dict[str, Any]] = []
    for _, body in re.findall(
        r'<div[^>]*class="[^"]*tap-rich-content__row[^"]*"[^>]*'
        r'data-rich-content-index="(\d+)"[^>]*>(.*?)</div>',
        segment,
        re.S,
    ):
        images = [
            html.unescape(src)
            for src in re.findall(r'<img[^>]+src="([^"]+)"', body)
        ]
        images = [
            image
            for image in images
            if "tapimg.com" in image and not image.lower().split("?")[0].endswith(".gif")
        ]
        text = html.unescape(_NODWIKI_TAG.sub(" ", body))
        text = re.sub(r"\s+", " ", text).strip()
        rows.append({"text": text, "images": images})
    return rows


def _taptap_og_image(raw_html: str) -> str:
    match = re.search(
        r'<meta[^>]+property="og:image"[^>]+content="([^"]+)"', raw_html, re.I
    )
    if match is None:
        match = re.search(
            r'<meta[^>]+content="([^"]+)"[^>]+property="og:image"', raw_html, re.I
        )
    if match is None:
        return ""
    return activity_cover(html.unescape(match.group(1)))


def _taptap_published_at(raw_html: str, fallback: datetime) -> datetime:
    match = re.search(
        r'<meta[^>]+content="([^"]+)"[^>]+(?:property|name)="(?:article:published_time|bytedance:published_time)"',
        raw_html,
        re.I,
    )
    if match is None:
        match = re.search(
            r'<meta[^>]+(?:property|name)="(?:article:published_time|bytedance:published_time)"[^>]+content="([^"]+)"',
            raw_html,
            re.I,
        )
    if match is not None:
        parsed = parse_time(match.group(1))
        if parsed is not None:
            return parsed
    return fallback


def _taptap_feed_posts(
    feed_url_template: str, pages: int, *, max_posts: int = 60
) -> list[tuple[str, str]]:
    """按页读取 TapTap 官方动态列表，返回 (moment_id, title)。"""
    headers = {
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "User-Agent": BILIGAME_HEADERS["User-Agent"],
    }
    posts: list[tuple[str, str]] = []
    seen: set[str] = set()
    for page_no in range(1, pages + 1):
        try:
            request = urllib.request.Request(
                feed_url_template.format(page=page_no), headers=headers
            )
            with urllib.request.urlopen(request, timeout=SRA_TIMEOUT_SECONDS) as response:
                page = response.read(4 * 1024 * 1024).decode("utf-8", errors="replace")
        except (urllib.error.URLError, OSError, TimeoutError, ValueError):
            continue
        for anchor in _WW_TAPTAP_ANCHOR.finditer(page):
            moment_id = anchor.group(1)
            if moment_id in seen:
                continue
            body = anchor.group(2)
            title_match = re.search(
                r'itemprop="name"[^>]*>(.*?)</span>', body, re.S | re.I
            )
            if title_match is None:
                continue
            title = html.unescape(_NODWIKI_TAG.sub("", title_match.group(1))).strip()
            if not title:
                continue
            seen.add(moment_id)
            posts.append((moment_id, title))
            if len(posts) >= max_posts:
                return posts
    return posts


def _nikki_clean_name(name: str) -> str:
    text = str(name or "").strip()
    match = re.search(r"「([^「」]+)」", text)
    if match is not None:
        return match.group(1).strip()[:MAX_ACTIVITY_NAME]
    return text[:MAX_ACTIVITY_NAME]


def _parse_nikki_activity_posts(
    raw_html: str, *, now: datetime, reference: datetime
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """从无限暖暖官方活动帖提取活动（带活动时间）与仅封面索引。"""
    activities: list[dict[str, Any]] = []
    cover_map: dict[str, str] = {}
    pending: dict[str, Any] | None = None
    pending_images: list[str] = []

    def finalize() -> None:
        nonlocal pending
        if pending is None:
            return
        name = _nikki_clean_name(pending.get("name") or "")
        cover = next((item for item in pending.get("images", []) if item), "")
        time_ranges = pending.get("time_ranges") or []
        if cover and name:
            cover_map.setdefault(_title_key(name), activity_cover(cover))
        if name and time_ranges:
            start_at, end_at = time_ranges[0]
            activities.append(
                {
                    "name": name,
                    "kind": "活动",
                    "startTime": iso(start_at),
                    "endTime": iso(end_at),
                    "cover": activity_cover(cover) if cover else "",
                }
            )
        pending = None

    for row in _tap_rich_rows(raw_html):
        # TapTap 富文本里配图通常放在下一个活动标题之前，先缓存，等标题出现再归属。
        if row.get("images"):
            pending_images.extend(row["images"])
        text = str(row.get("text") or "").strip()
        heading = None
        if text and len(text) <= 60 and "活动时间" not in text and "活动规则" not in text:
            heading_match = _NIKKI_HEADING_RE.match(text)
            if heading_match is not None:
                candidate = heading_match.group(1).strip()
                if candidate and candidate not in ("昨日之城，明日之声", "活动说明"):
                    heading = candidate
        if heading is not None:
            finalize()
            pending = {
                "name": heading,
                "images": list(pending_images),
                "time_ranges": [],
            }
            pending_images = []
            continue
        if pending is None:
            continue
        marker = text.find("活动时间")
        if marker >= 0:
            window = text[marker : marker + 160]
            parsed = _nikki_time_range(window, reference=reference, now=now)
            if parsed is not None:
                pending["time_ranges"].append(parsed)
        elif not pending["time_ranges"] and "—" in text and "年" in text and "月" in text:
            parsed = _nikki_time_range(text[:160], reference=reference, now=now)
            if parsed is not None and re.search(r"活动时间", text) is not None:
                pending["time_ranges"].append(parsed)
    finalize()
    return activities, cover_map


def fetch_nikki_activities_sync(now: datetime | None = None) -> dict[str, Any]:
    """无限暖暖：SRA 时间线 + TapTap 官方活动提醒/活动说明补齐配图与当期新活动。"""
    now = to_tz(now) if now is not None else datetime.now(UTC8)
    sra_items: list[dict[str, Any]] = []
    try:
        raw_sra = fetch_sra_activities_sync(NIKKI_SRA_CODE)
        sra_items = _sra_simple_activities(raw_sra, now=now)
    except Exception:  # noqa: BLE001 - 官方动态仍可独立提供数据
        sra_items = []
    posts = _taptap_feed_posts(NIKKI_TAPTAP_FEED_URL, NIKKI_TAPTAP_PAGES, max_posts=60)
    selected = [
        (moment_id, title)
        for moment_id, title in posts
        if any(word in title for word in ("活动开启提醒", "活动说明"))
    ][:6]
    taptap_activities: list[dict[str, Any]] = []
    cover_map: dict[str, str] = {}
    headers = {
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "User-Agent": BILIGAME_HEADERS["User-Agent"],
    }
    for moment_id, _title in selected:
        try:
            request = urllib.request.Request(
                f"https://www.taptap.cn/moment/{moment_id}", headers=headers
            )
            with urllib.request.urlopen(request, timeout=SRA_TIMEOUT_SECONDS) as response:
                raw = response.read(4 * 1024 * 1024).decode("utf-8", errors="replace")
        except (urllib.error.URLError, OSError, TimeoutError, ValueError):
            continue
        reference = _taptap_published_at(raw, now)
        parsed_activities, parsed_covers = _parse_nikki_activity_posts(
            raw, now=now, reference=reference
        )
        taptap_activities.extend(parsed_activities)
        for name_key, cover in parsed_covers.items():
            cover_map.setdefault(name_key, cover)
    # 合并前先规整名字（SRA 会带「」与活动后缀），再把 TapTap 的有效配图匹配到 SRA 活动上。
    for item in sra_items:
        item["name"] = _nikki_clean_name(item.get("name") or "")
        if item.get("cover"):
            continue
        matched = _match_activity_name_cover(item, cover_map)
        if matched:
            item["cover"] = matched
    merged = _merge_source_activities((taptap_activities, 3), (sra_items, 1))
    if not merged:
        raise ValueError("无限暖暖活动数据源暂不可用")
    return {"activities": merged}


# ---- 重返未来 1999：M9A 版本时间线 + TapTap 官方活动帖（细项活动与配图） ----

R1999_M9A_CN_URL = "https://api.github.com/repos/MAA1999/M9A/contents/data/activity/cn.json"
R1999_TAPTAP_FEED_URL = "https://www.taptap.cn/app/221062/topic?type=official&page={page}"
R1999_TAPTAP_PAGES = 5
_R1999_RANGE_RE = re.compile(
    r"(?:(\d{4})[年/])?(\d{1,2})[/月](\d{1,2})日?\s*"
    r"(\d{1,2}):(\d{2})\s*[-—~至]+\s*"
    r"(?:(\d{4})[年/])?(\d{1,2})[/月](\d{1,2})日?\s*"
    r"(\d{1,2}):(\d{2})"
)
_R1999_EXCLUDE = (
    "征集", "卡池", "表情包", "壁纸", "EP", "PV", "角色介绍", "1分钟", "音乐", "原声",
    "预下载", "更新公告", "更新维护", "维护公告", "问答", "访谈", "同人", "周边", "预售",
    "展览", "手办", "礼包", "返场", "服饰", "潮流", "播报", "漫画", "壁纸",
)
_R1999_INCLUDE = ("活动", "开启", "开幕", "签到", "轶事", "玩法", "系统")


def _r1999_title_name(title: str, time_window: str = "") -> str:
    text = html.unescape(title or "").strip()
    if "轶事" in text:
        match = re.search(r"「([^」]+)」", time_window or "") or re.search(
            r"「([^」]+)」", text
        )
        if match is not None:
            return f"轶事 · {match.group(1).strip()}"[:MAX_ACTIVITY_NAME]
    match = re.search(r"「([^」]+)」", text) or re.search(r"【([^】]+)】", text)
    if match is not None:
        core = match.group(1).strip()
        if "签到" in text and "签到" not in core:
            core = f"{core}签到活动"
        elif "角色剧情" in text and "剧情" not in core:
            core = f"{core}·角色剧情"
        return core[:MAX_ACTIVITY_NAME]
    cleaned = re.sub(
        r"(即将开启|现已开启|正式开启|即将开幕|现已开幕|开幕).*$", "", text
    ).strip("！!。 ")
    cleaned = re.sub(r"^(策略布阵团战玩法|剧情拓展系统|全新活动|限时活动)", "", cleaned).strip()
    return (cleaned or text or "活动")[:MAX_ACTIVITY_NAME]


def _r1999_ranges_from_window(
    window: str, *, reference: datetime, now: datetime
) -> list[tuple[datetime, datetime]]:
    ranges: list[tuple[datetime, datetime]] = []
    for match in _R1999_RANGE_RE.finditer(window or ""):
        y1, m1, d1, h1, mi1, y2, m2, d2, h2, mi2 = match.groups()
        start_at = _now_cn_datetime(
            y1, m1, d1, int(h1), int(mi1), reference=reference
        )
        if start_at is None:
            continue
        end_at = _now_cn_datetime(
            y2, m2, d2, int(h2), int(mi2), reference=start_at, roll_forward=False
        )
        if end_at is None:
            continue
        if not y2 and end_at < start_at:
            try:
                end_at = end_at.replace(year=end_at.year + 1)
            except ValueError:
                continue
        if end_at <= start_at or end_at < now - timedelta(hours=ACTIVITY_STALE_HOURS):
            continue
        ranges.append((start_at, end_at))
    return ranges


def _fetch_r1999_m9a_versions_sync(now: datetime) -> list[dict[str, Any]]:
    request = urllib.request.Request(
        R1999_M9A_CN_URL,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "AutoMas-BetterMas-ActivityCalendar",
        },
    )
    with urllib.request.urlopen(request, timeout=SRA_TIMEOUT_SECONDS) as response:
        payload = json.loads(response.read(4 * 1024 * 1024).decode("utf-8", errors="replace"))
    content = payload.get("content") if isinstance(payload, Mapping) else None
    if not isinstance(content, str) or not content:
        raise ValueError("M9A 活动数据为空")
    raw = json.loads(base64.b64decode(content).decode("utf-8", errors="replace"))
    if not isinstance(raw, Mapping):
        raise ValueError("M9A 活动数据格式异常")
    horizon = now - timedelta(hours=ACTIVITY_STALE_HOURS)
    versions: list[dict[str, Any]] = []
    for key, value in raw.items():
        if not isinstance(value, Mapping):
            continue
        start_at = _epoch_to_datetime(value.get("start_time"))
        end_at = _epoch_to_datetime(value.get("end_time"))
        if start_at is None or end_at is None or end_at <= start_at or end_at < horizon:
            continue
        version_name = str(value.get("version_name") or "").strip()
        label = f"{key} {version_name}".strip() if version_name else str(key)
        versions.append(
            {
                "key": str(key),
                "versionName": version_name,
                "name": label[:MAX_ACTIVITY_NAME],
                "startAt": start_at,
                "endAt": end_at,
            }
        )
    versions.sort(key=lambda item: item["startAt"])
    return versions


def fetch_r1999_activities_sync(now: datetime | None = None) -> dict[str, Any]:
    """重返未来 1999：M9A 版本时间线 + TapTap 官方动态中的当期活动（带活动时间与配图）。"""
    now = to_tz(now) if now is not None else datetime.now(UTC8)
    versions: list[dict[str, Any]] = []
    try:
        versions = _fetch_r1999_m9a_versions_sync(now)
    except Exception:  # noqa: BLE001 - TapTap 仍可提供当期活动
        versions = []
    version_keys = [item["versionName"] for item in versions if item.get("versionName")]
    posts = _taptap_feed_posts(R1999_TAPTAP_FEED_URL, R1999_TAPTAP_PAGES, max_posts=60)
    candidates: list[tuple[str, str, bool]] = []
    for moment_id, title in posts:
        if any(word in title for word in _R1999_EXCLUDE):
            continue
        is_version = any(key in title for key in version_keys) and "版本" in title and any(
            word in title for word in ("现已开幕", "现已开启", "即将开启", "即将开幕")
        )
        if not is_version and not any(word in title for word in _R1999_INCLUDE):
            continue
        candidates.append((moment_id, title, is_version))
    headers = {
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "User-Agent": BILIGAME_HEADERS["User-Agent"],
    }
    taptap_activities: list[dict[str, Any]] = []
    version_covers: dict[str, str] = {}
    seen_names: set[str] = set()
    for moment_id, title, is_version in candidates[:18]:
        try:
            request = urllib.request.Request(
                f"https://www.taptap.cn/moment/{moment_id}", headers=headers
            )
            with urllib.request.urlopen(request, timeout=SRA_TIMEOUT_SECONDS) as response:
                raw = response.read(4 * 1024 * 1024).decode("utf-8", errors="replace")
        except (urllib.error.URLError, OSError, TimeoutError, ValueError):
            continue
        cover = _taptap_og_image(raw)
        if is_version:
            for key in version_keys:
                if key in title and key not in version_covers and cover:
                    version_covers[key] = cover
            continue
        reference = _taptap_published_at(raw, now)
        marker = raw.find("tap-rich-content__row")
        segment = raw[max(0, marker - 200) : marker + 80_000] if marker >= 0 else raw
        plain = html.unescape(_NODWIKI_TAG.sub(" ", segment))
        plain = re.sub(r"\s+", " ", plain)
        time_marker = plain.find("活动时间")
        if time_marker < 0:
            time_marker = plain.find("开启时间")
        if time_marker < 0:
            continue
        window = plain[time_marker : time_marker + 260]
        ranges = _r1999_ranges_from_window(window, reference=reference, now=now)
        if not ranges:
            continue
        name = _r1999_title_name(title, window)
        name_key = _title_key(name)
        if not name_key or name_key in seen_names:
            continue
        seen_names.add(name_key)
        start_at = min(item[0] for item in ranges)
        end_at = max(item[1] for item in ranges)
        taptap_activities.append(
            {
                "name": name,
                "kind": "活动",
                "startTime": iso(start_at),
                "endTime": iso(end_at),
                "cover": cover,
            }
        )
    version_entries: list[dict[str, Any]] = []
    for item in versions:
        version_entries.append(
            {
                "name": item["name"],
                "kind": "版本主线",
                "startTime": iso(item["startAt"]),
                "endTime": iso(item["endAt"]),
                "cover": version_covers.get(item["versionName"], ""),
            }
        )
    merged = _merge_source_activities((version_entries, 1), (taptap_activities, 2))
    if not merged:
        raise ValueError("重返未来1999活动数据源暂不可用")
    return {"activities": merged}


# ---- 碧蓝航线：碧蓝海事局 WIKI「活动日历」维基文本 + 逐活动封面解析 ----

AZUR_LANE_WIKI_API = "https://wiki.biligame.com/blhx/api.php"
AZUR_LANE_WIKI_PAGE = "活动日历"
AZUR_LANE_WIKI_HEADERS = {
    "User-Agent": BILIGAME_HEADERS["User-Agent"],
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Referer": "https://wiki.biligame.com/blhx/",
}
AZUR_LANE_WORLD_COVER = (
    "https://i0.hdslb.com/bfs/new_dyn/67bf8f9d99263e6aef28c0682903ae2f233114659.png"
)
_AZUR_LANE_ROW_RE = re.compile(
    r"\[\[(?P<page>[^\]|]+?)(?:\|(?P<label>[^\]]*))?\]\]\s*"
    r"<small>\s*"
    r"(?:(?P<sy>\d{4})\.)?(?P<sm>\d{1,2})\.(?P<sd>\d{1,2})\s*[-~—–]\s*"
    r"(?:(?P<ey>\d{4})\.)?(?P<em>\d{1,2})\.(?P<ed>\d{1,2})\s*"
    r"</small>"
)
_AZUR_LANE_IMG_TAG_RE = re.compile(r"<img\b[^>]*>", re.I)
_AZUR_LANE_ATTR_RE = re.compile(r'([a-zA-Z_-]+)="([^"]*)"')
_AZUR_LANE_THUMB_RE = re.compile(
    r"^(https://patchwiki\.biligame\.com/images/[^/]+)/thumb/(.+?)/[^/]+$"
)
_AZUR_LANE_GENERIC_TOKENS = {
    "活动", "限时", "开启", "特别", "特别巡游", "巡游", "投票", "回礼", "赠礼",
    "福利", "签到", "挑战", "复刻", "版本", "准备", "作战", "计划", "剧情",
    "纪念", "今日", "信标", "蓝图", "蓝图补完", "蓝图补完计划",
}
_AZUR_LANE_ICON_WORDS = (
    "头像", "表情", "折扣券", "优惠券", "头像框", "小图", "徽章", "代币", "积分",
    "奖券", "道具", "装备", "教材", "科研", "物资", "家具币", "聊天气泡", "角色卡",
    "表情包", "小图标",
)
_AZUR_LANE_GOOD_WORDS = (
    "预告图", "宣传图", "海报", "主视觉", "过场图", "活动福利", "活动图", "插画",
    "贺图", "纪念图", "新闻图", "头图", "banner", "宣传",
)
_AZUR_LANE_VIDEO_WORDS = ("剧情图标", "视频", "pv封面", "实况")


def _azurlane_api_json(
    params: Mapping[str, Any], cache: dict[tuple[tuple[str, str], ...], Any]
) -> Any:
    key = tuple(sorted((str(k), str(v)) for k, v in params.items()))
    if key in cache:
        return cache[key]
    query = urllib.parse.urlencode(params)
    request = urllib.request.Request(
        f"{AZUR_LANE_WIKI_API}?{query}", headers=AZUR_LANE_WIKI_HEADERS
    )
    with urllib.request.urlopen(request, timeout=SRA_TIMEOUT_SECONDS) as response:
        data = json.loads(
            response.read(4 * 1024 * 1024).decode("utf-8", errors="replace")
        )
    cache[key] = data
    return data


def _azurlane_imageinfo(
    titles: list[str], cache: dict[tuple[tuple[str, str], ...], Any]
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for index in range(0, len(titles), 20):
        chunk = titles[index : index + 20]
        data = _azurlane_api_json(
            {
                "action": "query",
                "titles": "|".join(chunk),
                "prop": "imageinfo",
                "iiprop": "url|size|mime",
                "iiurlwidth": 960,
                "format": "json",
                "formatversion": "2",
            },
            cache,
        )
        for page in data.get("query", {}).get("pages", []):
            info = (page.get("imageinfo") or [{}])[0]
            if not info:
                continue
            out.append(
                {
                    "title": str(page.get("title") or ""),
                    "url": str(info.get("thumburl") or info.get("url") or ""),
                    "width": int(info.get("width") or 0),
                    "height": int(info.get("height") or 0),
                    "mime": str(info.get("mime") or ""),
                    "source": "file",
                }
            )
    return out


def _azurlane_search_files(
    query: str, cache: dict[tuple[tuple[str, str], ...], Any]
) -> list[dict[str, Any]]:
    query = query.strip()
    if not query:
        return []
    data = _azurlane_api_json(
        {
            "action": "query",
            "list": "search",
            "srsearch": query,
            "srnamespace": 6,
            "srlimit": 6,
            "format": "json",
            "formatversion": "2",
        },
        cache,
    )
    titles = [item["title"] for item in data.get("query", {}).get("search", [])]
    return _azurlane_imageinfo(titles, cache) if titles else []


def _azurlane_date_files(
    prefix: str, cache: dict[tuple[tuple[str, str], ...], Any]
) -> list[dict[str, Any]]:
    data = _azurlane_api_json(
        {
            "action": "query",
            "list": "allimages",
            "aiprefix": prefix,
            "ailimit": 50,
            "aiprop": "url|size|mime",
            "format": "json",
            "formatversion": "2",
        },
        cache,
    )
    out: list[dict[str, Any]] = []
    for image in data.get("query", {}).get("allimages", []):
        out.append(
            {
                "title": str(image.get("name") or ""),
                "url": str(image.get("url") or ""),
                "width": int(image.get("width") or 0),
                "height": int(image.get("height") or 0),
                "mime": str(image.get("mime") or ""),
                "source": "date",
            }
        )
    return out


def _azurlane_page_images(
    page: str, cache: dict[tuple[tuple[str, str], ...], Any]
) -> list[dict[str, Any]]:
    data = _azurlane_api_json(
        {
            "action": "parse",
            "page": page,
            "prop": "text",
            "format": "json",
            "formatversion": "2",
        },
        cache,
    )
    text = str((data.get("parse") or {}).get("text") or "")
    out: list[dict[str, Any]] = []
    for match in _AZUR_LANE_IMG_TAG_RE.finditer(text):
        attrs = {
            key: html.unescape(value)
            for key, value in _AZUR_LANE_ATTR_RE.findall(match.group(0))
        }
        src = attrs.get("data-src") or attrs.get("src") or ""
        if not src.startswith("http") or ".svg" in src.lower():
            continue
        width = int(re.sub(r"\D", "", attrs.get("width") or "0") or 0)
        height = int(re.sub(r"\D", "", attrs.get("height") or "0") or 0)
        thumb = _AZUR_LANE_THUMB_RE.match(src)
        url = (
            f"{thumb.group(1)}/{thumb.group(2)}" if thumb else src
        )
        title = attrs.get("alt") or Path(url.split("?")[0]).name
        out.append(
            {
                "title": title,
                "url": url,
                "width": width,
                "height": height,
                "mime": "",
                "source": "page",
            }
        )
    return out


def _azurlane_norm(text: object) -> str:
    return re.sub(
        r"[\s·•・：:！!？?（）()\[\]「」『』\-—–_/|,，。.]+", "", str(text or "")
    ).lower()


def _azurlane_strip_suffix(name: str) -> str:
    return re.sub(r"[（(][^）)]*[）)]", "", str(name or "")).strip()


def _azurlane_tokens(name: str) -> list[str]:
    raw = _azurlane_strip_suffix(name)
    parts = re.split(
        r"[\s·•・：:！!？?（）()\[\]「」『』\-—–_/|,，。.]+", raw
    )
    out: list[str] = []
    for part in parts:
        part = part.strip()
        if len(part) < 2 or part in _AZUR_LANE_GENERIC_TOKENS:
            continue
        out.append(part)
    return out


def _azurlane_search_queries(name: str) -> list[str]:
    raw = _azurlane_strip_suffix(name)
    for mark in ("「", "」", "『", "』"):
        raw = raw.replace(mark, "")
    queries: list[str] = []
    if raw:
        queries.append(raw)
    tokens = _azurlane_tokens(name)
    if tokens:
        joined = " ".join(tokens[:3])
        if joined and joined not in queries:
            queries.append(joined)
        longest = sorted(tokens, key=len, reverse=True)[0]
        if longest and longest not in queries:
            queries.append(longest)
    return queries[:3]


def _azurlane_cover_score(
    name: str, page: str, candidate: Mapping[str, Any], used_count: int = 0
) -> float:
    width = int(candidate.get("width") or 0)
    height = int(candidate.get("height") or 0)
    title = str(candidate.get("title") or "")
    if width < 80 or height < 80 or candidate.get("mime") == "image/svg+xml":
        return -9999.0
    # 道具 / 头像 / 折扣券等小图标不是活动海报；宁可缺图，也不把图标当封面。
    if width < 300 or height < 150:
        return -9999.0
    if any(word in title for word in _AZUR_LANE_ICON_WORDS):
        return -9999.0
    if any(word in title for word in _AZUR_LANE_VIDEO_WORDS):
        return -9999.0
    haystack = _azurlane_norm(f"{title} {candidate.get('url') or ''}")
    name_norm = _azurlane_norm(_azurlane_strip_suffix(name))
    aspect = width / height if height else 0.0
    score = 0.0
    if aspect >= 1.25:
        score += 40
    if aspect >= 1.6:
        score += 12
    if aspect >= 2.3:
        score += 12
    if 0.9 <= aspect < 1.25:
        score += 8
    if width >= 1600:
        score += 26
    elif width >= 1000:
        score += 20
    elif width >= 600:
        score += 12
    elif width >= 300:
        score += 6
    matched_tokens = 0
    if name_norm and name_norm in haystack:
        score += 85
    else:
        for token in _azurlane_tokens(name):
            if _azurlane_norm(token) in haystack:
                matched_tokens += 1
                score += 28
    if any(word in title for word in _AZUR_LANE_GOOD_WORDS):
        score += 16
    base_page = page.split("#", 1)[0]
    page_norm = _azurlane_norm(
        re.sub(r"活动专题|专题|活动", "", base_page)
    )
    is_hero = width >= 800 and aspect >= 2.5
    page_matches_name = bool(name_norm and name_norm in page_norm)
    if matched_tokens == 0 and not page_matches_name and is_hero:
        # 页面头图只留给该页面主活动，子活动 / 无关活动不抢头图。
        return -9999.0
    source = candidate.get("source")
    if source == "page":
        if page_matches_name:
            score += 42
        if is_hero:
            if page_matches_name or (name_norm and name_norm in haystack):
                score += 34
        elif width >= 500 and aspect >= 1.3:
            score += 14
        elif width < 120:
            score -= 55
        if not matched_tokens and not (name_norm and name_norm in haystack):
            score -= 8
    elif source == "date" and matched_tokens == 0 and not (name_norm and name_norm in haystack):
        # 日期前缀图池混有当天其它活动的预告图 / 纪念图，标题对不上活动名时不能借用。
        return -9999.0
    if candidate.get("mime") == "image/gif":
        score -= 8
    if aspect < 0.9:
        score -= 30
    if width < 200:
        score -= 14
    if used_count:
        score -= 1000 * used_count
    return score


def _azurlane_version_cover(
    base_page: str,
    date_files: Mapping[str, list[dict[str, Any]]],
    page_images: Mapping[str, list[dict[str, Any]]],
) -> str:
    """从活动所在版本更新页挑一张大型宣传图作为版本兜底封面。"""
    best_url = ""
    best_score = -1e9
    for source, pool in (
        ("date", date_files.get(base_page, [])),
        ("page", page_images.get(base_page, [])),
    ):
        for candidate in pool:
            url = str(candidate.get("url") or "")
            width = int(candidate.get("width") or 0)
            height = int(candidate.get("height") or 0)
            title = str(candidate.get("title") or "")
            if not url or width < 300 or height < 150 or candidate.get("mime") == "image/svg+xml":
                continue
            aspect = width / max(1, height)
            if aspect < 1.15:
                continue
            if any(word in title for word in _AZUR_LANE_ICON_WORDS):
                continue
            if any(word in title for word in _AZUR_LANE_VIDEO_WORDS):
                continue
            score = 0.0
            if any(
                word in title
                for word in ("预告图", "主视觉", "活动图", "活动福利", "海报", "宣传图", "头图", "banner")
            ):
                score += 60
            if any(word in title for word in ("纪念图", "实装", "公告图")):
                score -= 40
            score += 20 if source == "date" else 8
            if width >= 1600:
                score += 30
            elif width >= 1000:
                score += 20
            elif width >= 700:
                score += 10
            if aspect >= 1.6:
                score += 20
            elif aspect >= 1.4:
                score += 10
            if score > best_score:
                best_score = score
                best_url = url
    return best_url


def _azurlane_resolve_covers(
    rows: list[dict[str, Any]],
    fallback_indices: set[int] | None = None,
) -> list[str]:
    """为每条碧蓝航线活动找一张独立的 WIKI 官方配图。

    优先使用 BWIKI 文件空间里与活动名匹配的官方海报 / 预告图 / 剧情 CG，
    其次使用活动所在公告页或专题页里的活动配图（按活动名去重），
    避免之前所有活动共用同一张固定封面。
    """
    cache: dict[tuple[tuple[str, str], ...], Any] = {}
    page_images: dict[str, list[dict[str, Any]]] = {}
    date_files: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        base_page = str(row["page"]).split("#", 1)[0]
        if base_page and base_page not in page_images:
            try:
                page_images[base_page] = _azurlane_page_images(base_page, cache)
            except Exception:  # noqa: BLE001 - 单页失败不影响整批封面
                page_images[base_page] = []
        match = re.search(
            r"(\d{4})年(\d{1,2})月(\d{1,2})日", base_page
        )
        if base_page and match and base_page not in date_files:
            prefix = f"{match.group(1)}年{match.group(2)}月{match.group(3)}日"
            try:
                date_files[base_page] = _azurlane_date_files(prefix, cache)
            except Exception:  # noqa: BLE001
                date_files[base_page] = []
    candidates_by_name: dict[str, list[dict[str, Any]]] = {}
    search_cache: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        name = str(row["name"])
        if "世界巡游" in name:
            candidates_by_name[name] = []
            continue
        base_page = str(row["page"]).split("#", 1)[0]
        candidates: list[dict[str, Any]] = []
        for query in _azurlane_search_queries(name):
            if query not in search_cache:
                try:
                    search_cache[query] = _azurlane_search_files(query, cache)
                except Exception:  # noqa: BLE001
                    search_cache[query] = []
            candidates.extend(search_cache[query])
        candidates.extend(date_files.get(base_page, []))
        candidates.extend(page_images.get(base_page, []))
        seen: set[tuple[str, str]] = set()
        unique: list[dict[str, Any]] = []
        for candidate in candidates:
            key = (str(candidate.get("url") or ""), str(candidate.get("title") or ""))
            if key in seen:
                continue
            seen.add(key)
            unique.append(candidate)
        candidates_by_name[name] = unique

    used: dict[str, int] = {}
    covers: list[str] = []
    # 先处理专题页 / 公告页的主活动，再让同页子活动挑剩下的图。
    order = sorted(
        range(len(rows)),
        key=lambda index: (
            0
            if _azurlane_norm(_azurlane_strip_suffix(rows[index]["name"]))
            in _azurlane_norm(
                re.sub(
                    r"活动专题|专题|活动",
                    "",
                    str(rows[index]["page"]).split("#", 1)[0],
                )
            )
            else 1,
            index,
        ),
    )
    selected: dict[int, str] = {}
    for index in order:
        row = rows[index]
        name = str(row["name"])
        if "世界巡游" in name:
            selected[index] = AZUR_LANE_WORLD_COVER
            continue
        scored = [
            (
                _azurlane_cover_score(
                    name,
                    str(row["page"]),
                    candidate,
                    used.get(str(candidate.get("url") or ""), 0),
                ),
                candidate,
            )
            for candidate in candidates_by_name.get(name, [])
        ]
        scored.sort(key=lambda item: item[0], reverse=True)
        url = ""
        for score, candidate in scored:
            if score <= -9000:
                continue
            candidate_url = str(candidate.get("url") or "")
            if candidate_url and not used.get(candidate_url):
                url = candidate_url
                used[candidate_url] = used.get(candidate_url, 0) + 1
                break
        # 找不到独立海报时用所在版本更新页的大型宣传图兜底，不再留空或拿图标冒充。
        if not url:
            base_page = str(row["page"]).split("#", 1)[0]
            url = _azurlane_version_cover(base_page, date_files, page_images)
            if url and fallback_indices is not None:
                fallback_indices.add(index)
        selected[index] = url
    return [selected.get(index, "") for index in range(len(rows))]


def fetch_azurlane_activities_sync(now: datetime | None = None) -> dict[str, Any]:
    now = to_tz(now) if now is not None else datetime.now(UTC8)
    query = urllib.parse.urlencode(
        {
            "action": "parse",
            "page": AZUR_LANE_WIKI_PAGE,
            "prop": "wikitext",
            "format": "json",
            "formatversion": "2",
        }
    )
    request = urllib.request.Request(
        f"{AZUR_LANE_WIKI_API}?{query}", headers=AZUR_LANE_WIKI_HEADERS
    )
    with urllib.request.urlopen(request, timeout=SRA_TIMEOUT_SECONDS) as response:
        payload = json.loads(response.read(4 * 1024 * 1024).decode("utf-8", errors="replace"))
    parse = payload.get("parse") if isinstance(payload, Mapping) else None
    wikitext = parse.get("wikitext") if isinstance(parse, Mapping) else None
    if not isinstance(wikitext, str) or not wikitext:
        raise ValueError("碧蓝航线 WIKI 活动日历为空")
    wikitext = re.sub(r"<!--.*?-->", "", wikitext, flags=re.S)
    horizon = now - timedelta(hours=ACTIVITY_STALE_HOURS)
    raw_rows: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for match in _AZUR_LANE_ROW_RE.finditer(wikitext):
        page = html.unescape(match.group("page") or "").strip()
        label = html.unescape(match.group("label") or "").strip()
        name = label or page
        if name.startswith("「") and name.endswith("」"):
            name = name[1:-1].strip()
        if not name:
            continue
        sm, sd = int(match.group("sm")), int(match.group("sd"))
        em, ed = int(match.group("em")), int(match.group("ed"))
        try:
            if match.group("sy"):
                start_dt = datetime(
                    int(match.group("sy")), sm, sd, 10, 0, tzinfo=UTC8
                )
            else:
                start_dt = datetime(now.year, sm, sd, 10, 0, tzinfo=UTC8)
                if start_dt < now - timedelta(days=180):
                    start_dt = start_dt.replace(year=now.year + 1)
            if match.group("ey"):
                end_dt = datetime(
                    int(match.group("ey")), em, ed, 23, 59, tzinfo=UTC8
                )
            else:
                end_dt = datetime(start_dt.year, em, ed, 23, 59, tzinfo=UTC8)
                if end_dt < start_dt:
                    end_dt = end_dt.replace(year=start_dt.year + 1)
        except ValueError:
            continue
        if end_dt < horizon or end_dt <= start_dt:
            continue
        key = (name, iso(start_dt))
        if key in seen:
            continue
        seen.add(key)
        raw_rows.append(
            {
                "name": name,
                "page": page,
                "startTime": iso(start_dt),
                "endTime": iso(end_dt),
            }
        )
    if not raw_rows:
        raise ValueError("碧蓝航线活动日历没有可用活动")
    fallback_indexes: set[int] = set()
    try:
        covers = _azurlane_resolve_covers(raw_rows, fallback_indexes)
    except Exception:  # noqa: BLE001 - 封面解析失败时留空，不影响时间同步
        covers = [
            AZUR_LANE_WORLD_COVER
            if "世界巡游" in str(row.get("name") or "")
            else ""
            for row in raw_rows
        ]
    out = [
        {
            "name": str(row["name"])[:MAX_ACTIVITY_NAME],
            "kind": "活动",
            "startTime": row["startTime"],
            "endTime": row["endTime"],
            "cover": covers[index],
            "coverFallback": index in fallback_indexes,
        }
        for index, row in enumerate(raw_rows)
    ]
    out.sort(key=lambda entry: (entry["startTime"], entry["name"]))
    return {"activities": out}


async def fetch_game_activities(code: str) -> dict[str, Any]:
    """按游戏路由到最全的活动源，任何官方源异常都回退 SRA 公共接口。"""
    if code in ("ys", "sr"):
        base: list[dict[str, Any]] = []
        version_cover = ""
        try:
            raw_sra = await fetch_sra_activities(code)
            base = raw_sra.get("activities", []) or []
            version_cover = activity_cover(raw_sra.get("cover"))
        except Exception:  # noqa: BLE001 - 仍可依赖 Wiki / 官方公告
            base = []
        wiki: list[dict[str, Any]] = []
        try:
            wiki = (
                await asyncio.to_thread(fetch_biligame_activities_sync, code)
            ).get("activities", []) or []
        except Exception:  # noqa: BLE001
            wiki = []
        official: list[dict[str, Any]] = []
        try:
            official = (
                await asyncio.to_thread(fetch_mihoyo_ann_activities_sync, code)
            ).get("activities", []) or []
        except Exception:  # noqa: BLE001
            official = []
        merged = _merge_source_activities((base, 2), (wiki, 1), (official, 3))
        if merged:
            payload = {"activities": merged}
            if version_cover:
                payload["versionCover"] = version_cover
            return payload
        raise ValueError("活动数据源暂不可用")
    elif code == "nte":
        base = []
        version_cover = ""
        try:
            raw_sra = await fetch_sra_activities(code)
            base = raw_sra.get("activities", []) or []
            version_cover = activity_cover(raw_sra.get("cover"))
        except Exception:  # noqa: BLE001
            base = []
        nodwiki: list[dict[str, Any]] = []
        try:
            nodwiki = (
                await asyncio.to_thread(fetch_nte_nodwiki_activities_sync)
            ).get("activities", []) or []
        except Exception:  # noqa: BLE001
            nodwiki = []
        merged = _merge_source_activities((base, 1), (nodwiki, 2))
        if merged:
            payload = {"activities": merged}
            if version_cover:
                payload["versionCover"] = version_cover
            return payload
        raise ValueError("活动数据源暂不可用")
    elif code == "ww":
        base = []
        version_cover = ""
        try:
            raw_sra = await fetch_sra_activities(code)
            base = raw_sra.get("activities", []) or []
            version_cover = activity_cover(raw_sra.get("cover"))
        except Exception:  # noqa: BLE001
            base = []
        taptap: list[dict[str, Any]] = []
        try:
            taptap = (
                await asyncio.to_thread(fetch_ww_taptap_activities_sync)
            ).get("activities", []) or []
        except Exception:  # noqa: BLE001
            taptap = []
        merged = _merge_source_activities((base, 1), (taptap, 3))
        if merged:
            payload = {"activities": merged}
            if version_cover:
                payload["versionCover"] = version_cover
            return payload
        raise ValueError("活动数据源暂不可用")
    elif code == "ak":
        try:
            payload = await asyncio.to_thread(fetch_ak_activities_sync)
            if payload.get("activities"):
                return payload
        except Exception:  # noqa: BLE001 - 回退 SRA
            pass
    elif code == "end":
        try:
            payload = await asyncio.to_thread(fetch_end_ake_activities_sync)
            if payload.get("activities"):
                return payload
        except Exception:  # noqa: BLE001 - 回退 SRA
            pass
    elif code == "xtlr":
        try:
            return await fetch_xtlr_official_activities()
        except Exception as exc:  # noqa: BLE001 - 回退 SRA
            logger.warning("bettermas: 星塔旅人官方活动源不可用，回退 SRA：%s", exc)
    elif code == "ba":
        try:
            payload = await asyncio.to_thread(fetch_ba_activities_sync)
            if payload.get("activities"):
                return payload
        except Exception:  # noqa: BLE001 - 回退 SRA 国服
            pass
        raw_sra = await fetch_sra_activities("ba-cn")
        sra_activities = _sra_simple_activities(
            raw_sra, now=datetime.now(UTC8)
        )
        if sra_activities:
            return {"activities": sra_activities}
        raise ValueError("蔚蓝档案活动数据源暂不可用")
    elif code == "nikki":
        return await asyncio.to_thread(fetch_nikki_activities_sync)
    elif code == "r1999":
        return await asyncio.to_thread(fetch_r1999_activities_sync)
    elif code == "azurlane":
        return await asyncio.to_thread(fetch_azurlane_activities_sync)
    return await fetch_sra_activities(code)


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
            "games": [],
            "failedGames": [],
            "message": "还没有选择要同步活动的游戏",
            "created": 0,
            "updated": 0,
            "removed": 0,
            "total": len(old_list),
        }
        return old_list, outcome

    fetcher: Fetcher = fetch or fetch_game_activities
    done: list[str] = []
    failed: list[str] = []
    fresh: dict[str, dict[str, Any]] = {}
    fetch_semaphore = asyncio.Semaphore(max(1, GAME_FETCH_CONCURRENCY))

    async def _fetch_one(
        code: str,
    ) -> tuple[str, str, list[dict[str, Any]], str]:
        label = game_label(code)
        async with fetch_semaphore:
            try:
                payload = await fetcher(code)
                if not isinstance(payload, Mapping) or not isinstance(
                    payload.get("activities"), list
                ):
                    return code, label, [], "活动数据格式无法识别"
                entries = parse_sra_payload(payload, source=code, now=now)
                version_cover = activity_cover(
                    payload.get("versionCover") or payload.get("cover")
                )
                if version_cover:
                    for entry in entries:
                        entry["_versionCover"] = version_cover
                return code, label, entries, ""
            except Exception as error:  # noqa: BLE001 - 单个游戏失败不影响其余游戏
                reason = str(error) or type(error).__name__
                return code, label, [], reason

    results = await asyncio.gather(*(_fetch_one(code) for code in selected))
    for code, label, entries, error in results:
        if error:
            failed.append(f"{label}：{error}")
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

        # 异环 / 终末地的动态图源可能返回动画 WebP 或发灰的小尺寸页签图；
        # 个别动态图源（星铁异相仲裁、绝区零戏梦不知归处）只有竖版长图，横条里会被裁成空白，统一优先用精修静态图。
        for entry in fresh.values():
            if not _match_static_cover(entry):
                continue
            name_key = _title_key(entry.get("name"))
            if entry["game"] in ("nte", "end", "ww") or name_key.startswith(
                _title_key("异相仲裁")
            ) or name_key == _title_key("戏梦不知归处"):
                entry["cover"] = ""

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

        # 单活动海报与精修静态图都找不到时，先使用当前游戏版本的官方宣传图兜底，
        # 再借用同游戏其它活动的真实配图，最后还有通用兜底图；绝不留下空封面。
        game_cover_pool: dict[str, list[str]] = {}
        for entry in list(fresh.values()) + list(old_list):
            if entry.get("coverFallback"):
                continue
            cover = activity_cover(entry.get("cover"))
            if not cover:
                continue
            pool = game_cover_pool.setdefault(str(entry.get("game") or ""), [])
            if cover not in pool:
                pool.append(cover)
        for entry in fresh.values():
            version_cover = str(entry.pop("_versionCover", "") or "")
            if entry.get("cover") or entry.get("coverCache"):
                continue
            if version_cover:
                entry["cover"] = version_cover
                entry["coverFallback"] = True
                continue
            game_pool = game_cover_pool.get(entry["game"], [])
            if game_pool:
                entry["cover"] = game_pool[0]
                entry["coverFallback"] = True
                continue
            fallback_asset = (
                GAME_VERSION_FALLBACK_COVERS.get(entry["game"]) or GENERIC_FALLBACK_COVER
            )
            cached_fallback = await cache_static_cover(fallback_asset, cache_dir)
            if cached_fallback:
                entry["coverCache"] = normalize_cover_cache(cached_fallback)
                entry["coverFallback"] = True

        url_entries = [
            entry
            for entry in fresh.values()
            if entry.get("cover") and not entry.get("coverCache")
        ]
        cover_urls = sorted({entry["cover"] for entry in url_entries})
        if cover_urls:
            cover_semaphore = asyncio.Semaphore(max(1, COVER_DOWNLOAD_CONCURRENCY))

            async def _cache_cover_isolated(url: str) -> str:
                try:
                    async with cover_semaphore:
                        return await cache_cover(url, cache_dir)
                except Exception as exc:  # noqa: BLE001 - 单张封面失败不影响整次同步
                    logger.warning("bettermas: 缓存活动封面失败（%s）：%s", url, exc)
                    return ""

            cached = await asyncio.gather(
                *(_cache_cover_isolated(url) for url in cover_urls)
            )
            by_url = {
                url: value if isinstance(value, str) else ""
                for url, value in zip(cover_urls, cached)
            }
            for entry in url_entries:
                entry["coverCache"] = normalize_cover_cache(
                    by_url.get(entry["cover"], "")
                )

        # 极端情况下外链下载 / 缓存失败或仍未写入本地缓存时，再补一张本地兜底图，
        # 保证 coverCache 始终可用（即使 cover 外链仍在，前端也能加载本地兜底）。
        for entry in fresh.values():
            if entry.get("coverCache"):
                continue
            fallback_asset = (
                GAME_VERSION_FALLBACK_COVERS.get(entry["game"]) or GENERIC_FALLBACK_COVER
            )
            cached_fallback = await cache_static_cover(fallback_asset, cache_dir)
            if cached_fallback:
                entry["coverCache"] = normalize_cover_cache(cached_fallback)
                entry["coverFallback"] = True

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
        "games": list(selected),
        "failedGames": [code for code in selected if code not in done_set],
        "message": _sync_message(done, failed, len(activities), created, updated, removed),
        "created": created,
        "updated": updated,
        "removed": removed,
        "total": len(activities),
    }
    return activities, outcome


def _last_sync_time(store: Mapping[str, Any]) -> datetime | None:
    if not isinstance(store, Mapping):
        return None
    sync = store.get("sync")
    last_raw = sync.get("lastAt") if isinstance(sync, Mapping) else None
    if not last_raw:
        last_raw = store.get("lastSyncAt")
    return parse_time(last_raw)


def is_sync_fresh(
    store: Mapping[str, Any],
    now: datetime,
    *,
    cooldown_minutes: object = AUTO_SYNC_COOLDOWN_MINUTES,
    games: object = None,
) -> bool:
    """距上次成功同步是否仍在缓存窗口（默认 30 分钟）内。

    只有上次同步整体成功、没有失败游戏，并且（传入 ``games`` 时）已成功覆盖
    当前所选的全部游戏，才视为可复用缓存；失败同步或新增未同步的游戏都必须重新同步。
    """
    last = _last_sync_time(store)
    if last is None or not isinstance(store, Mapping):
        return False
    sync = store.get("sync")
    if not isinstance(sync, Mapping):
        return False
    if not bool(sync.get("ok", False)):
        return False
    if sync.get("failedGames"):
        return False
    if games is not None:
        requested = parse_games(games)
        if not requested:
            return False
        synced = set(parse_games(sync.get("games")))
        if not set(requested).issubset(synced):
            return False
    try:
        minutes = max(0, int(cooldown_minutes))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        minutes = AUTO_SYNC_COOLDOWN_MINUTES
    if minutes <= 0:
        return False
    return to_tz(now) - last < timedelta(minutes=minutes)


def should_auto_sync(
    store: Mapping[str, Any],
    *,
    games: object,
    now: datetime,
    enabled: bool | None = None,
    auto_sync: bool | None = None,
    interval_hours: object = None,
    cooldown_minutes: object = AUTO_SYNC_COOLDOWN_MINUTES,
) -> bool:
    """AUTO-MAS 启动后自动同步是否应执行。

    - 只看独立的「启动后自动同步」开关与已选游戏，不再受总开关 ``enabled`` 约束；
      ``enabled`` 仅作为旧调用方的兼容别名（未传 ``auto_sync`` 时沿用）。
    - ``interval_hours`` 仅为旧配置兼容保留，不再参与调度。
    - 距上次成功且覆盖当前所选游戏的同步不足 ``cooldown_minutes`` 分钟时返回 False，
      失败同步或新增游戏不会命中缓存。
    """
    del interval_hours
    active = auto_sync if auto_sync is not None else enabled
    if not active or not parse_games(games):
        return False
    return not is_sync_fresh(
        store, now, cooldown_minutes=cooldown_minutes, games=games
    )


def plan_startup_sync(
    done: bool,
    store: Mapping[str, Any],
    *,
    auto_sync: bool,
    games: object,
    now: datetime,
    cooldown_minutes: object = AUTO_SYNC_COOLDOWN_MINUTES,
) -> tuple[bool, str]:
    """首次巡检的启动同步判定，返回 ``(下一次 done, action)``。

    首次调用（``done=False``）无论是否满足条件都会结束本次启动判定，因此启动后
    用户再修改 ``Games`` / ``AutoSync`` 不会触发自动同步。action 取值：
    ``already_done`` / ``disabled`` / ``cached`` / ``sync``。
    """
    if done:
        return True, "already_done"
    if not auto_sync or not parse_games(games):
        return True, "disabled"
    if not should_auto_sync(
        store,
        auto_sync=auto_sync,
        games=games,
        now=now,
        cooldown_minutes=cooldown_minutes,
    ):
        return True, "cached"
    return True, "sync"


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
    interval_hours: object = DEFAULT_INTERVAL_HOURS,
    auto_sync: bool | None = None,
    attach_to_notification: bool = False,
    cooldown_minutes: object = AUTO_SYNC_COOLDOWN_MINUTES,
    now: datetime,
) -> dict[str, Any]:
    """组装活动日历页面所需的完整视图：设置快照、同步状态、时效台账、未来 7 天时间线。"""
    now = to_tz(now)
    selected = parse_games(games)
    selected_set = set(selected)
    raw_store = store if isinstance(store, Mapping) else new_store()
    all_activities = normalize_activities(raw_store.get("activities"))
    activities = [row for row in all_activities if row["game"] in selected_set]
    auto_sync_value = bool(auto_sync) if auto_sync is not None else bool(enabled)
    try:
        cooldown_value = max(0, int(cooldown_minutes))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        cooldown_value = AUTO_SYNC_COOLDOWN_MINUTES
    sync_cached = is_sync_fresh(
        raw_store, now, cooldown_minutes=cooldown_value, games=selected
    )

    ledger: list[dict[str, Any]] = []
    summary = {"total": len(activities), "ongoing": 0, "ending": 0, "upcoming": 0, "ended": 0}
    for entry in activities:
        start_at = parse_time(entry.get("startAt")) if entry.get("startAt") else None
        end_at = parse_time(entry.get("endAt"))
        if end_at is None:
            continue
        status, days_left = _activity_status(start_at, end_at, now)
        summary[status] = int(summary.get(status, 0)) + 1
        days_to_start: int | None = None
        if status == "upcoming" and start_at is not None:
            days_to_start = max(
                1, int(math.ceil((start_at - now).total_seconds() / 86400))
            )
        elapsed_ratio: float | None = None
        if start_at is not None and end_at > start_at:
            total_seconds = (end_at - start_at).total_seconds()
            elapsed_ratio = round(
                max(0.0, min(1.0, (now - start_at).total_seconds() / total_seconds)),
                4,
            )
        ledger.append(
            {
                **entry,
                "gameLabel": game_label(entry["game"]),
                "status": status,
                "daysLeft": days_left,
                "daysToStart": days_to_start,
                "elapsedRatio": elapsed_ratio,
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
        "games": parse_games(sync.get("games")),
        "failedGames": list(sync.get("failedGames") or []),
        "cached": sync_cached,
    }
    return {
        "enabled": bool(enabled),
        "autoSync": auto_sync_value,
        "attachToNotification": bool(attach_to_notification),
        "games": selected,
        "gamesText": ",".join(selected),
        "intervalHours": clamp_interval_hours(interval_hours),
        "syncCooldownMinutes": cooldown_value,
        "syncCached": sync_cached,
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


# ==================== 活动通知（随任务通知附送 / 手动发送） ====================


def _notify_short(at: datetime) -> str:
    return f"{at:%m-%d %H:%M}"


def build_notification_summary(
    view: Mapping[str, Any],
    *,
    now: datetime | None = None,
    days: int = NOTIFY_DAYS,
    max_items: int = NOTIFY_MAX_ITEMS,
) -> dict[str, Any]:
    """汇总未来 ``days`` 天内即将结束 / 即将开始的活动，生成通知标题、纯文本与 HTML。"""
    raw_now = to_tz(now) if now is not None else parse_time(
        view.get("now") if isinstance(view, Mapping) else None
    )
    now_dt = to_tz(raw_now) if raw_now is not None else datetime.now(UTC8)
    span = max(1, int(days))
    horizon = now_dt + timedelta(days=span)
    start_day = now_dt.date()
    end_day = (horizon - timedelta(seconds=1)).date()
    title = f"活动日历 · 未来 {span} 天提醒（{start_day:%m/%d} - {end_day:%m/%d}）"
    raw_games = view.get("games") if isinstance(view, Mapping) else None
    selected = parse_games(raw_games)
    games_text = "、".join(game_label(code) for code in selected) or "未选择游戏"
    empty: dict[str, Any] = {
        "empty": True,
        "title": title,
        "caption": "",
        "text": title,
        "html": "",
        "ending": [],
        "starting": [],
        "total": 0,
        "days": span,
        "start": start_day.isoformat(),
        "end": end_day.isoformat(),
    }
    if not selected:
        empty["reason"] = "no-games"
        empty["emptyText"] = "未选择要同步的游戏，无法生成活动通知。"
        empty["text"] = f"{title}\n\n{empty['emptyText']}"
        empty["html"] = f"<p>{html.escape(empty['emptyText'])}</p>"
        return empty
    rows = view.get("activities") if isinstance(view, Mapping) else None
    ending: list[dict[str, Any]] = []
    starting: list[dict[str, Any]] = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, Mapping):
            continue
        code = str(row.get("game") or "")
        if code not in selected:
            continue
        name = str(row.get("name") or "").strip()
        if not name:
            continue
        label = str(row.get("gameLabel") or game_label(code))
        start_at = parse_time(row.get("startAt")) if row.get("startAt") else None
        end_at = parse_time(row.get("endAt"))
        if end_at is None or end_at <= now_dt:
            continue
        status, days_left = _activity_status(start_at, end_at, now_dt)
        base = {
            "game": code,
            "gameLabel": label,
            "name": name,
            "externalKey": str(row.get("externalKey") or ""),
            "coverCache": str(row.get("coverCache") or ""),
            "startAt": iso(start_at) if start_at is not None else None,
            "endAt": iso(end_at),
        }
        if status in ("ongoing", "ending") and end_at <= horizon:
            ending.append(
                {
                    **base,
                    "at": iso(end_at),
                    "atText": _notify_short(end_at),
                    "daysLeft": days_left,
                    "detail": f"{_notify_short(end_at)} 结束（剩余 {days_left} 天）",
                }
            )
        elif start_at is not None and now_dt < start_at <= horizon:
            starting.append(
                {
                    **base,
                    "at": iso(start_at),
                    "atText": _notify_short(start_at),
                    "detail": f"{_notify_short(start_at)} 开始",
                }
            )
    ending.sort(key=lambda item: (item["at"], item["game"], item["name"]))
    starting.sort(key=lambda item: (item["at"], item["game"], item["name"]))
    limit = max(1, int(max_items))
    ending = ending[:limit]
    starting = starting[:limit]
    total = len(ending) + len(starting)
    result = {
        "empty": total == 0,
        "title": title,
        "ending": ending,
        "starting": starting,
        "total": total,
        "days": span,
        "start": start_day.isoformat(),
        "end": end_day.isoformat(),
        "games": selected,
        "gamesText": games_text,
    }
    if total == 0:
        empty_text = f"未来 {span} 天内没有即将开始或即将结束的活动。"
        result["reason"] = "empty"
        result["emptyText"] = empty_text
        result["text"] = f"{title}\n已选游戏：{games_text}\n\n{empty_text}"
        result["html"] = (
            f"<div style=\"font-family:inherit;\"><p style=\"margin:0 0 8px;\">"
            f"<b>{html.escape(title)}</b></p>"
            f"<p style=\"margin:0 0 8px;color:#64748b;\">已选游戏：{html.escape(games_text)}</p>"
            f"<p style=\"margin:0;color:#64748b;\">{html.escape(empty_text)}</p></div>"
        )
        return result
    text_lines = [title, f"已选游戏：{games_text}", ""]
    html_parts = [
        "<div style=\"font-family:inherit;\">",
        f"<p style=\"margin:0 0 6px;\"><b>{html.escape(title)}</b></p>",
        f"<p style=\"margin:0 0 12px;color:#64748b;\">已选游戏：{html.escape(games_text)}</p>",
    ]
    if ending:
        text_lines.append(f"【即将结束 · {len(ending)} 项】")
        html_parts.append(
            f"<p style=\"margin:12px 0 4px;font-weight:600;\">即将结束 · {len(ending)} 项</p>"
            "<ul style=\"margin:0;padding-left:18px;\">"
        )
        for item in ending:
            text_lines.append(f"- {item['gameLabel']} · {item['name']}：{item['detail']}")
            html_parts.append(
                f"<li style=\"margin:4px 0;\"><b>{html.escape(item['gameLabel'])}</b> · "
                f"{html.escape(item['name'])} "
                f"<span style=\"color:#d97706;\">{html.escape(item['detail'])}</span></li>"
            )
        html_parts.append("</ul>")
        text_lines.append("")
    if starting:
        text_lines.append(f"【即将开始 · {len(starting)} 项】")
        html_parts.append(
            f"<p style=\"margin:12px 0 4px;font-weight:600;\">即将开始 · {len(starting)} 项</p>"
            "<ul style=\"margin:0;padding-left:18px;\">"
        )
        for item in starting:
            text_lines.append(f"- {item['gameLabel']} · {item['name']}：{item['detail']}")
            html_parts.append(
                f"<li style=\"margin:4px 0;\"><b>{html.escape(item['gameLabel'])}</b> · "
                f"{html.escape(item['name'])} "
                f"<span style=\"color:#2563eb;\">{html.escape(item['detail'])}</span></li>"
            )
        html_parts.append("</ul>")
        text_lines.append("")
    html_parts.append(
        f"<p style=\"margin:12px 0 0;color:#94a3b8;font-size:12px;\">"
        f"共 {total} 项活动节点 · BetterMas 活动日历</p></div>"
    )
    result["text"] = "\n".join(text_lines).rstrip()
    result["html"] = "".join(html_parts)
    result["caption"] = (
        f"即将结束 {len(ending)} 项 · 即将开始 {len(starting)} 项，完整日程见图片"
    )
    return result


async def send_activity_notification(
    view: Mapping[str, Any],
    *,
    cover_dir: str | os.PathLike[str] | None = None,
    attempts: int = 2,
    retry_delay: float = 1.5,
) -> dict[str, Any]:
    """把当前所选游戏未来 7 天的活动提醒合并渲染成一张图片，并通过 AUTO-MAS 通知渠道发送。"""
    summary = build_notification_summary(view)
    if summary.get("empty"):
        return {
            "ok": False,
            "skipped": True,
            "reason": str(summary.get("reason") or "empty"),
            "title": summary["title"],
            "total": 0,
            "message": str(summary.get("emptyText") or "未来 7 天内没有需要提醒的活动"),
        }
    try:
        from auto_mas_core.notify import NotificationImage, Notify, NotifyPayload  # type: ignore
    except Exception as exc:  # noqa: BLE001 - 宿主通知模块不可用时给出明确原因
        return {
            "ok": False,
            "skipped": False,
            "title": summary["title"],
            "total": summary["total"],
            "message": f"活动通知发送失败：通知模块不可用（{type(exc).__name__}: {exc}）",
        }
    png = b""
    image_id = "bettermas-activity-summary"
    alt = str(summary.get("title") or "活动日历提醒")
    try:
        from .activity_notify_image import render_activity_notification_image

        png = await asyncio.to_thread(
            render_activity_notification_image, summary, cover_dir=cover_dir
        )
    except Exception:
        # 图片渲染依赖 Pillow / 字体；失败时退回文字版，保证提醒仍能送达
        png = b""
    if png:
        caption = str(summary.get("caption") or summary.get("text") or alt)
        image_html = build_image_notification_html(
            title=alt,
            caption=caption,
            image_id=image_id,
            alt=alt,
        )
        payload = NotifyPayload(
            title=summary["title"],
            text=caption,
            html=image_html,
            images=(
                NotificationImage(
                    id=image_id,
                    data=png,
                    alt=alt,
                    mime_type="image/png",
                ),
            ),
        )
    else:
        payload = NotifyPayload(
            title=summary["title"], text=summary["text"], html=summary["html"]
        )
    try:
        dispatch = await Notify.send_global(
            payload,
            include_system=False,
            empty_policy="skip",
            attempts=max(1, int(attempts)),
            retry_delay=max(0.0, float(retry_delay)),
        )
    except Exception as exc:  # noqa: BLE001 - 通知渠道异常不应打断任务收尾
        return {
            "ok": False,
            "skipped": False,
            "title": summary["title"],
            "total": summary["total"],
            "message": f"活动通知发送失败：{type(exc).__name__}: {exc}",
        }
    succeeded = len(getattr(dispatch, "succeeded", ()) or ())
    attempted = int(getattr(dispatch, "attempted", 0) or 0)
    failed = [str(item) for item in (getattr(dispatch, "failed", ()) or ())]
    base = {
        "title": summary["title"],
        "total": summary["total"],
        "sent": succeeded,
        "attempted": attempted,
        "image": bool(png),
        "imageBytes": len(png),
    }
    if succeeded <= 0:
        if attempted <= 0:
            message = "活动通知发送失败：未配置可用的通知渠道"
        else:
            tail = f"（{'; '.join(failed[:3])}）" if failed else ""
            message = f"活动通知发送失败{tail}"
        return {**base, "ok": False, "skipped": False, "message": message}
    return {
        **base,
        "ok": True,
        "skipped": False,
        "message": (
            f"已发送活动通知（{succeeded} 个渠道，共 {summary['total']} 项"
            f"{'，图片提醒' if png else ''}）"
        ),
    }


__all__ = [
    "ACTIVITY_STALE_HOURS",
    "AUTO_SYNC_COOLDOWN_MINUTES",
    "NOTIFY_DAYS",
    "NOTIFY_MAX_ITEMS",
    "build_notification_summary",
    "is_sync_fresh",
    "send_activity_notification",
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