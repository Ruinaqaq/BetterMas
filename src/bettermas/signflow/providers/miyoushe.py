"""米游社社区签到 Provider：真实协议实现（游戏签到 + 可选米游币讨论区签到）。

本模块是 BetterMas（MIT）的独立实现，只参考公开可见的协议事实（接口地址、
act_id、签名盐、请求头与错误码语义），不复制旧 SignFlow（AGPL）源码。

设计要点：
- 只做协议、签名与风控语义解析，不直接改账本；凭据刷新 / 验证标记通过
  :class:`ProviderContext` 上的回调交给服务层持久化；
- 游戏开关键为 ``miyoushe:<game_biz>``，未配置的开关按开启处理；
- 风控 / 人机验证归类为 ``risk`` 结果或 ``captcha`` 错误，由状态机暂停到下一周期。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import random
import re
import secrets
import string
import time
import uuid
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Mapping

import httpx

from ..accounts import AccountRecord
from ..state import (
    ERR_AUTH,
    ERR_CAPTCHA,
    ERR_NETWORK,
    ERR_PLATFORM,
    RESULT_ALREADY,
    RESULT_FAILED,
    RESULT_RISK,
    RESULT_SKIPPED,
    RESULT_SUCCESS,
    GameResult,
    Outcome,
    SignError,
    Target,
)
from ._common import (
    SmsCaptchaRequired,
    looks_like_ua_block,
    resolve_proxy,
    swap_user_agent,
)
from .base import ProviderContext

logger = logging.getLogger("bettermas.signflow.providers.miyoushe")

PLATFORM = "miyoushe"
LABEL = "米游社"
UTC8 = timezone(timedelta(hours=8))

ROLES_URL = "https://api-takumi.mihoyo.com/binding/api/getUserGameRolesByCookie"
SIGN_URL = "https://api-takumi.mihoyo.com/event/luna/sign"
ZZZ_SIGN_URL = "https://act-nap-api.mihoyo.com/event/luna/zzz/sign"
ZZZ_INFO_URL = "https://act-nap-api.mihoyo.com/event/luna/zzz/info"
ZZZ_HOME_URL = "https://act-nap-api.mihoyo.com/event/luna/zzz/home"
PLANET_SIGN_URL = "https://api-takumi.mihoyo.com/event/luna/hyg/sign"
PLANET_INFO_URL = "https://api-takumi.mihoyo.com/event/luna/hyg/info"
PLANET_HOME_URL = "https://api-takumi.mihoyo.com/event/luna/hyg/home"
HOME_URL = "https://api-takumi.mihoyo.com/event/luna/home"
INFO_URL = "https://api-takumi.mihoyo.com/event/luna/info"

PASSPORT_COOKIE_URL = "https://api-takumi.mihoyo.com/auth/api/getCookieAccountInfoBySToken"
PASSPORT_WEB_CREATE_QR_URL = (
    "https://passport-api.mihoyo.com/account/ma-cn-passport/web/createQRLogin"
)
PASSPORT_APP_CREATE_QR_URL = (
    "https://passport-api.mihoyo.com/account/ma-cn-passport/app/createQRLogin"
)
PASSPORT_APP_QUERY_QR_URL = (
    "https://passport-api.mihoyo.com/account/ma-cn-passport/app/queryQRLoginStatus"
)
PASSPORT_APP_ID = "bll8iq97cem8"
PASSPORT_APP_VERSION = "2.90.1"
PASSPORT_SMS_VERSION = "2.106.2"
PASSPORT_LOGIN_CAPTCHA_URL = (
    "https://passport-api.mihoyo.com/account/ma-cn-verifier/verifier/createLoginCaptcha"
)
PASSPORT_LOGIN_BY_MOBILE_CAPTCHA_URL = (
    "https://passport-api.mihoyo.com/account/ma-cn-passport/app/loginByMobileCaptcha"
)
PASSPORT_SMS_RSA_MODULUS = int(
    "c3bde91d3cc1cddc06219bfbe4b494fe609afb708e4372c34aa9db31e43657d200"
    "ee585b888f377006eb6b2183cd9912751bcc9b0c817ba035b6784a66e6c31b2fd"
    "cecf44c5709dbeaae7e75a842dbaa3d17c6d3132296821c5488e743df3e94c557"
    "d5edfe19b2570a24a0e5c59401200a7f900a01ace766c5a1832dca2fb111",
    16,
)
PASSPORT_SMS_RSA_EXPONENT = 65537
PASSPORT_SMS_RSA_KEY_BYTES = 128
PASSPORT_APP_SALT = "xV8v4Qu54lUKrEYFZkJhB8cuOh9Asafs"
PASSPORT_APP_SCAN_QR_URL = (
    "https://passport-api.mihoyo.com/account/ma-cn-passport/app/scanQRLogin"
)
PASSPORT_APP_CONFIRM_QR_URL = (
    "https://passport-api.mihoyo.com/account/ma-cn-passport/app/confirmQRLogin"
)
PASSPORT_WEB_QUERY_QR_URL = (
    "https://passport-api.mihoyo.com/account/ma-cn-passport/web/queryQRLoginStatus"
)
PASSPORT_QR_SALT = "dDIQHbKOdaPaLuvQKVzUzqdeCaxjtaPV"

# 米游社游戏社区请求签名盐（公开协议常量）。
SALT_WEB = "DlOUwIupfU6YespEUWDJmXtutuXV6owG"
SALT_DATA = "t0qEgfub6cvueAPgR5m9aQWWVciEer7v"

BBS_API = "https://bbs-api.miyoushe.com"
BBS_SALT = "9c7b896d7483e9070b27c55f1959c4d5"
BBS_APP_VERSION = "2.117.0"
BBS_UA = "okhttp/4.9.3"
BBS_FALLBACK_UA = "okhttp/4.12.0"
APP_USER_AGENT = (
    "Mozilla/5.0 (Linux; Android 12; Unspecified Device) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Version/4.0 Chrome/103.0.5060.129 Mobile Safari/537.36 "
    "miHoYoBBS/2.99.1"
)
APP_FALLBACK_USER_AGENT = (
    "Mozilla/5.0 (Linux; Android 13; 2211133C) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Version/4.0 Chrome/116.0.5845.163 Mobile Safari/537.36 "
    "miHoYoBBS/2.99.1"
)
# UA 风控兜底：主 UA 被 WAF/HTML 验证页拦截时，切到同客户端家族的备用 UA 重试一次。
UA_FALLBACKS: dict[str, str] = {
    APP_USER_AGENT: APP_FALLBACK_USER_AGENT,
    BBS_UA: BBS_FALLBACK_UA,
}


def _fallback_user_agent(headers: Mapping[str, str]) -> str:
    for key, value in headers.items():
        if key.lower() == "user-agent":
            return UA_FALLBACKS.get(str(value).strip(), "")
    return ""
SIGN_GIDS = ("2", "5", "6", "8")
MAX_TASK_COUNT = 20

# 限流语义：与蛋挞启动器（FufuLauncher）米游社签到保持一致，限流不等于风控。
RATE_LIMIT_RETCODE = -500004
MAX_RATE_LIMIT_RETRIES = 2
RATE_LIMIT_MAX_WAIT = 30.0

_COIN_TASK_KEY = "continuous_sign"


@dataclass(frozen=True, slots=True)
class GameSpec:
    id: str
    name: str
    act_id: str
    sign_url: str = SIGN_URL
    info_url: str = INFO_URL
    home_url: str = HOME_URL
    extra_headers: Mapping[str, str] = field(default_factory=dict)


def _act_headers(origin: str = "https://act.mihoyo.com") -> dict[str, str]:
    return {"Origin": origin, "Referer": f"{origin}/"}


def _webstatic_signin_headers(path: str) -> dict[str, str]:
    """崩坏3 / 崩坏学园2 / 未定事件簿的签到活动挂在 webstatic 域下，需匹配对应 Referer/Origin。"""

    origin = "https://webstatic.mihoyo.com"
    return {"Origin": origin, "Referer": f"{origin}{path}"}


GAMES: dict[str, GameSpec] = {
    "hk4e_cn": GameSpec(
        id="hk4e_cn",
        name="原神",
        act_id="e202311201442471",
        extra_headers={"x-rpc-signgame": "hk4e", **_act_headers()},
    ),
    "hkrpg_cn": GameSpec(
        id="hkrpg_cn",
        name="崩坏：星穹铁道",
        act_id="e202304121516551",
        extra_headers=_act_headers(),
    ),
    "nap_cn": GameSpec(
        id="nap_cn",
        name="绝区零",
        act_id="e202406242138391",
        sign_url=ZZZ_SIGN_URL,
        info_url=ZZZ_INFO_URL,
        home_url=ZZZ_HOME_URL,
        extra_headers={
            "x-rpc-signgame": "zzz",
            "Host": "act-nap-api.mihoyo.com",
            **_act_headers(),
        },
    ),
    "bh2_cn": GameSpec(
        id="bh2_cn",
        name="崩坏学园2",
        act_id="e202203291431091",
        extra_headers=_webstatic_signin_headers(
            "/bbs/event/signin/bh2/index.html?act_id=e202203291431091"
        ),
    ),
    "bh3_cn": GameSpec(
        id="bh3_cn",
        name="崩坏3",
        act_id="e202306201626331",
        extra_headers=_webstatic_signin_headers(
            "/bbs/event/signin/bh3/index.html?act_id=e202306201626331"
        ),
    ),
    "nxx_cn": GameSpec(
        id="nxx_cn",
        name="未定事件簿",
        act_id="e202202251749321",
        extra_headers=_webstatic_signin_headers(
            "/bbs/event/signin/nxx/index.html?act_id=e202202251749321"
        ),
    ),
    "hyg_cn": GameSpec(
        id="hyg_cn",
        name="星布谷地",
        act_id="e202611241658231",
        sign_url=PLANET_SIGN_URL,
        info_url=PLANET_INFO_URL,
        home_url=PLANET_HOME_URL,
        extra_headers={"x-rpc-signgame": "hyg", **_act_headers()},
    ),
}

GAME_ORDER: tuple[str, ...] = (
    "hk4e_cn",
    "hkrpg_cn",
    "nap_cn",
    "bh2_cn",
    "bh3_cn",
    "nxx_cn",
    "hyg_cn",
)

_UID_KEYS = (
    "stuid",
    "stuid_v2",
    "ltuid",
    "account_id",
    "login_uid",
    "ltuid_v2",
    "account_id_v2",
)
_AUTH_ALIASES = {
    "cookie_token_v2": "cookie_token",
    "stoken_v2": "stoken",
    "mid_v2": "mid",
    "ltmid_v2": "mid",
    "account_mid_v2": "mid",
}


# ── 异常 ────────────────────────────────────────────────────────────────────


class _RiskResponse(Exception):
    """接口返回空响应 / 非 JSON / 403 等疑似风控信号。"""


class _RateLimited(_RiskResponse):
    """接口限流（HTTP 429）：等待 Retry-After / 退避后可以重试，不等同于风控。"""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class _RateLimitExhausted(Exception):
    """限流重试耗尽：属于可重试的平台失败，不等同于风控或人机验证。"""


class _AuthExpired(Exception):
    """登录态失效，可尝试用 stoken / cookie_token_v2 刷新。"""


class _RefreshFailed(Exception):
    """刷新凭据的业务性失败（不是网络故障）。"""


class _CoinVerification(Exception):
    """米游币讨论区签到触发人机验证。"""


class _CoinFailed(Exception):
    """米游币任务业务性失败。"""


# ── 请求头 / 签名 / Cookie 工具 ─────────────────────────────────────────────


def base_headers() -> dict[str, str]:
    return {
        "Accept": "application/json, text/plain, */*",
        "Origin": "https://webstatic.mihoyo.com",
        "x-rpc-app_version": "2.99.1",
        "User-Agent": APP_USER_AGENT,
        "x-rpc-client_type": "5",
        "Referer": "https://act.mihoyo.com/",
        "Accept-Encoding": "gzip, deflate",
        "Accept-Language": "zh-CN,en-US;q=0.8",
        "X-Requested-With": "com.mihoyo.hyperion",
        "x-rpc-channel": "miyousheluodi",
        "Connection": "keep-alive",
        "Content-Type": "application/json;charset=utf-8",
    }


def generate_ds(
    body: str = "",
    query: str = "",
    *,
    timestamp: int | str | None = None,
    nonce: str | None = None,
) -> str:
    """生成米游社 DS 签名：有 body/query 用数据盐，否则用 web 盐。"""

    stamp = str(int(time.time()) if timestamp is None else timestamp)
    rand = (
        nonce
        if nonce is not None
        else "".join(secrets.choice(string.ascii_lowercase + string.digits) for _ in range(6))
    )
    if body or query:
        raw = f"salt={SALT_DATA}&t={stamp}&r={rand}&b={body}&q={query}"
    else:
        raw = f"salt={SALT_WEB}&t={stamp}&r={rand}"
    return f"{stamp},{rand},{hashlib.md5(raw.encode('utf-8')).hexdigest()}"


def _passport_ds(body: str, timestamp: int | str | None = None, nonce: str | None = None) -> str:
    stamp = str(int(time.time()) if timestamp is None else timestamp)
    rand = nonce if nonce is not None else str(random.randint(100000, 200000))
    digest = hashlib.md5(
        f"salt={PASSPORT_QR_SALT}&t={stamp}&r={rand}&b={body}&q=".encode("utf-8")
    ).hexdigest()
    return f"{stamp},{rand},{digest}"


def parse_cookie(cookie: str) -> dict[str, str]:
    cookies: dict[str, str] = {}
    for item in str(cookie or "").split(";"):
        item = item.strip()
        if "=" not in item:
            continue
        key, value = item.split("=", 1)
        key = key.strip()
        if key:
            cookies[key] = value.strip()
    return cookies


def build_cookie(cookies: Mapping[str, str]) -> str:
    return "; ".join(f"{key}={value}" for key, value in cookies.items())


def get_stuid(cookies: Mapping[str, str]) -> str:
    for key in _UID_KEYS:
        value = str(cookies.get(key) or "").strip()
        if value:
            return value
    return ""


def _ensure_aliases(cookies: dict[str, str]) -> None:
    for source, target in _AUTH_ALIASES.items():
        if not cookies.get(target) and cookies.get(source):
            cookies[target] = cookies[source]
    uid = get_stuid(cookies)
    if uid:
        for key in ("stuid", "ltuid", "account_id", "login_uid"):
            if not cookies.get(key):
                cookies[key] = uid


def default_device_id(cookie: str) -> str:
    """按 Cookie 中的 UID 派生稳定设备 ID，减少 token 轮换带来的风控。"""

    try:
        seed = get_stuid(parse_cookie(cookie)) or str(cookie or "")
    except Exception:  # noqa: BLE001 - 兜底不因解析失败中断
        seed = str(cookie or "")
    return str(uuid.uuid3(uuid.NAMESPACE_URL, seed))


def merge_cookie_update(original: str, refreshed: str) -> str:
    """把刷新得到的新字段合并回原 Cookie，保留原有认证字段。"""

    current = parse_cookie(original)
    incoming = parse_cookie(refreshed)
    if not incoming:
        return original
    if not current:
        return refreshed
    merged = dict(current)
    for key, value in incoming.items():
        if value:
            merged[key] = value
    return build_cookie(merged)


class _RequestPacer:
    """单次签到运行内的请求节流器（对齐蛋挞启动器 MiyousheRequestPacer 的策略）。

    - 每个请求之间至少间隔 0.5–1.0 秒随机抖动，所有游戏请求共用同一个节流窗口；
    - 命中限流时通过 :meth:`defer` 设置全局冷却（Retry-After 或指数退避）；
    - 需要等待超过 30 秒时直接放弃本次请求，避免长时间阻塞签到。
    """

    def __init__(self, sleep: Callable[[float], Awaitable[Any]]) -> None:
        self._sleep = sleep
        self._next_at = 0.0
        self._cooldown_until = 0.0
        self._lock = asyncio.Lock()

    async def wait(self) -> bool:
        async with self._lock:
            now = time.monotonic()
            target = max(self._next_at, self._cooldown_until)
            delay = target - now
            if delay > RATE_LIMIT_MAX_WAIT:
                return False
            if delay > 0:
                await self._sleep(delay)
            self._next_at = time.monotonic() + random.uniform(0.5, 1.0)
            return True

    def defer(self, seconds: float) -> bool:
        seconds = max(0.0, float(seconds))
        if seconds > RATE_LIMIT_MAX_WAIT:
            return False
        until = time.monotonic() + seconds
        if until > self._cooldown_until:
            self._cooldown_until = until
        return True


def _parse_retry_after(value: str | None) -> float | None:
    """解析 Retry-After（秒数或 HTTP 日期），解析失败返回 None。"""

    text = str(value or "").strip()
    if not text:
        return None
    try:
        return max(0.0, float(text))
    except ValueError:
        try:
            when = parsedate_to_datetime(text)
        except (TypeError, ValueError):
            return None
        if when is None:
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())


def _coerce_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return int(value)
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


@dataclass(slots=True)
class MiyousheSession:
    cookies: dict[str, str]
    token: str
    uid: str
    device_id: str
    device_fp: str = ""
    # 同一次签到运行内只允许刷新一次凭据（单飞），避免多角色连续触发刷新接口。
    refresh_attempted: bool = False

    @property
    def stoken(self) -> str:
        return str(self.cookies.get("stoken") or "")

    @property
    def mid(self) -> str:
        return str(self.cookies.get("mid") or "")

    @property
    def cookie_token(self) -> str:
        return str(self.cookies.get("cookie_token") or "")

    @property
    def has_stoken_v2(self) -> bool:
        return bool(self.cookies.get("stoken_v2") or self.stoken.startswith("v2_"))


def build_session(
    token: str,
    *,
    device_id: str = "",
    device_fp: str = "",
) -> MiyousheSession:
    cookies = parse_cookie(token)
    _ensure_aliases(cookies)
    return MiyousheSession(
        cookies=cookies,
        token=token,
        uid=get_stuid(cookies),
        device_id=str(device_id or "").strip() or default_device_id(token),
        device_fp=str(device_fp or "").strip(),
    )


# ── 响应解析工具 ────────────────────────────────────────────────────────────


def _retcode(payload: Mapping[str, Any]) -> int:
    try:
        return int(payload.get("retcode") or 0)
    except (TypeError, ValueError):
        return -1


def _message(payload: Mapping[str, Any], default: str = "未知错误") -> str:
    return str(payload.get("message") or payload.get("msg") or default)


def _looks_auth_error(retcode: int, message: str) -> bool:
    if retcode in (-100, 10001, 10002):
        return True
    text = message.lower()
    return any(
        marker in text
        for marker in ("登录", "cookie", "stoken", "未登录", "失效", "重新登")
    )


def _parse_sign_day(value: Any) -> int:
    try:
        day = int(value or 0)
    except (TypeError, ValueError):
        return 0
    return day if day > 0 else 0


def _role_key(game_id: str, uid: str) -> str:
    return f"{game_id}:{uid}" if uid else game_id


def passport_rsa_encrypt(text: str) -> str:
    """米游社通行证登录参数使用的 RSA PKCS#1 v1.5 加密。"""

    data = str(text).encode("utf-8")
    if len(data) > PASSPORT_SMS_RSA_KEY_BYTES - 11:
        raise ValueError("待加密登录参数过长")
    pad_len = PASSPORT_SMS_RSA_KEY_BYTES - len(data) - 3
    padding = bytearray()
    while len(padding) < pad_len:
        chunk = secrets.token_bytes(max(8, pad_len - len(padding) + 8))
        padding.extend(byte for byte in chunk if byte != 0)
    block = b"\x00\x02" + bytes(padding[:pad_len]) + b"\x00" + data
    encrypted = pow(
        int.from_bytes(block, "big"), PASSPORT_SMS_RSA_EXPONENT, PASSPORT_SMS_RSA_MODULUS
    )
    return base64.b64encode(
        encrypted.to_bytes(PASSPORT_SMS_RSA_KEY_BYTES, "big")
    ).decode("ascii")


def extract_aigis_challenge(response: httpx.Response) -> dict[str, Any] | None:
    """从 x-rpc-aigis 响应头解析极验挑战；没有挑战时返回 None。"""

    raw = str(response.headers.get("x-rpc-aigis") or "").strip()
    if not raw:
        return None
    try:
        outer = json.loads(raw)
        data = outer.get("data") if isinstance(outer, dict) else None
        if isinstance(data, str):
            data = json.loads(data)
    except (TypeError, ValueError):
        return None
    if not isinstance(outer, dict) or not isinstance(data, dict):
        return None
    session_id = str(outer.get("session_id") or "").strip()
    gt = str(data.get("gt") or "").strip()
    if not session_id or not gt:
        return None
    challenge = str(data.get("challenge") or "").strip()
    use_v4 = bool(data.get("use_v4")) or bool(data.get("risk_type")) or not challenge
    return {
        "mode": "aigis" if use_v4 else "geetest3",
        "sessionId": session_id,
        "gt": gt,
        "challenge": challenge,
        "riskType": str(data.get("risk_type") or ""),
        "newCaptcha": bool(data.get("new_captcha", True)),
    }


# ── Provider ────────────────────────────────────────────────────────────────


class MiyousheProvider:
    """米游社平台 Provider：真实协议签到。"""

    name = PLATFORM
    label = LABEL

    def __init__(
        self,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 30.0,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
        delay_range: tuple[float, float] = (2.0, 8.0),
        proxy: str | None = None,
    ) -> None:
        self._transport = transport
        self._timeout = float(timeout)
        self._sleep = sleep
        self._delay_range = (float(delay_range[0]), float(delay_range[1]))
        self._proxy = proxy

    # ── Provider 协议 ──

    @property
    def game_options(self) -> list[dict[str, str]]:
        return [
            {"id": gid, "name": GAMES[gid].name, "key": f"{PLATFORM}:{gid}"}
            for gid in GAME_ORDER
        ]

    def build_targets(self, account: AccountRecord) -> list[Target]:
        if not str(account.MiyousheToken or "").strip():
            return []
        return [
            Target(
                id=f"{account.uid}:{PLATFORM}",
                name=account.name or account.uid,
                provider=PLATFORM,
                account_uid=account.uid,
                account_name=account.name,
            )
        ]

    async def sign(self, ctx: ProviderContext) -> Outcome:
        account = ctx.account
        raw_token = str(account.MiyousheToken or "").strip()
        if not raw_token:
            raise SignError("未配置米游社 Token", code=ERR_AUTH, retryable=False)

        device_id = str(account.miyoushe_device_id or "").strip() or default_device_id(raw_token)
        device_fp = str(account.miyoushe_device_fp or "").strip()
        state = build_session(raw_token, device_id=device_id, device_fp=device_fp)
        if not state.uid:
            raise SignError("米游社 Cookie 缺少 UID 字段", code=ERR_AUTH, retryable=False)

        try:
            async with self._client() as client:
                pacer = _RequestPacer(self._sleep)
                if not state.cookie_token and not state.stoken:
                    raise SignError(
                        "米游社凭据缺少认证字段（cookie_token 或 stoken+mid）",
                        code=ERR_AUTH,
                        retryable=False,
                    )
                if not state.cookie_token:
                    if not (state.stoken and state.mid):
                        raise SignError(
                            "米游社凭据缺少 cookie_token，且 stoken 缺少 mid 无法刷新",
                            code=ERR_AUTH,
                            retryable=False,
                        )
                    refreshed = await self._refresh_state(client, ctx, state)
                    if not refreshed:
                        raise SignError(
                            "米游社凭据缺少 cookie_token，且刷新失败，请重新登录",
                            code=ERR_AUTH,
                            retryable=False,
                        )

                roles = await self._roles_with_refresh(client, ctx, state, pacer=pacer)
                if not roles:
                    # 没有绑定角色时仍应执行米游币签到（若已开启），不要提前返回。
                    results: list[GameResult] = [
                        GameResult(
                            key=PLATFORM,
                            name=LABEL,
                            status=RESULT_SKIPPED,
                            reason="未找到米游社绑定的游戏角色",
                        )
                    ]
                    coin = await self._coin_result(client, ctx, state)
                    if coin is not None:
                        results.append(coin)
                    return Outcome(results=results)

                enabled = [
                    gid
                    for gid in GAME_ORDER
                    if account.switch(f"{PLATFORM}:{gid}", True)
                ]
                enabled_set = set(enabled)
                selected = [role for role in roles if role["game_biz"] in enabled_set]
                if not selected:
                    # 关闭全部绑定游戏的签到后，米游币签到仍独立执行。
                    results = [
                        GameResult(
                            key=PLATFORM,
                            name=LABEL,
                            status=RESULT_SKIPPED,
                            reason="已关闭全部绑定游戏的签到",
                        )
                    ]
                    coin = await self._coin_result(client, ctx, state)
                    if coin is not None:
                        results.append(coin)
                    return Outcome(results=results)

                results = []
                for index, role in enumerate(selected):
                    if index > 0 and self._delay_range[1] > 0:
                        await self._sleep(random.uniform(*self._delay_range))
                    game = GAMES[str(role["game_biz"])]
                    try:
                        results.append(
                            await self._game_with_refresh(client, ctx, state, game, role, pacer=pacer)
                        )
                    except (_RateLimited, _RateLimitExhausted) as exc:
                        results.append(
                            GameResult(
                                key=_role_key(game.id, str(role.get("game_uid") or "")),
                                name=game.name,
                                status=RESULT_FAILED,
                                reason=str(exc) or "接口限流，请稍后重试",
                            )
                        )
                    except _RiskResponse as exc:
                        results.append(
                            GameResult(
                                key=_role_key(game.id, str(role.get("game_uid") or "")),
                                name=game.name,
                                status=RESULT_RISK,
                                reason=str(exc) or "账号被风控，签到接口返回异常",
                            )
                        )

                coin = await self._coin_result(client, ctx, state)
                if coin is not None:
                    results.append(coin)
                return Outcome(results=results)
        except SignError:
            raise
        except (_RateLimited, _RateLimitExhausted) as exc:
            raise SignError(
                str(exc),
                code=ERR_PLATFORM,
                retryable=True,
            ) from exc
        except _RiskResponse as exc:
            raise SignError(
                str(exc) or "接口返回异常，疑似触发风控",
                code=ERR_CAPTCHA,
                retryable=True,
            ) from exc
        except httpx.HTTPError as exc:
            raise SignError(
                f"米游社网络请求失败：{exc.__class__.__name__}",
                code=ERR_NETWORK,
                retryable=True,
            ) from exc
        except Exception as exc:  # noqa: BLE001 - 协议未知异常按可重试处理
            logger.exception("bettermas.signflow: 米游社签到内部异常")
            raise SignError(
                f"米游社签到内部异常：{exc.__class__.__name__}",
                code=ERR_PLATFORM,
                retryable=True,
            ) from exc

    # ── HTTP 客户端 ──

    def _resolve_proxy(self) -> str | httpx.Proxy | None:
        return resolve_proxy(self._proxy)

    @asynccontextmanager
    async def _client(self):
        if self._transport is not None:
            async with httpx.AsyncClient(
                transport=self._transport,
                timeout=self._timeout,
                trust_env=False,
            ) as client:
                yield client
            return
        async with httpx.AsyncClient(
            proxy=self._resolve_proxy(),
            timeout=self._timeout,
            trust_env=False,
        ) as client:
            yield client

    async def _request_json(
        self,
        client: httpx.AsyncClient,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str],
        cookies: Mapping[str, str] | None = None,
        content: str | None = None,
    ) -> tuple[dict[str, Any], httpx.Response]:
        request_headers = dict(headers)
        if cookies:
            request_headers["Cookie"] = build_cookie(cookies)
        header_candidates = [request_headers]
        fallback_ua = _fallback_user_agent(request_headers)
        if fallback_ua:
            header_candidates.append(swap_user_agent(request_headers, fallback_ua))
        response: httpx.Response | None = None
        for index, candidate_headers in enumerate(header_candidates):
            try:
                response = await client.request(
                    method,
                    url,
                    headers=candidate_headers,
                    content=content,
                    timeout=self._timeout,
                )
            except httpx.HTTPError as exc:
                raise SignError(
                    f"米游社网络请求失败：{exc.__class__.__name__}",
                    code=ERR_NETWORK,
                    retryable=True,
                ) from exc
            if index + 1 < len(header_candidates) and looks_like_ua_block(response):
                logger.info(
                    "bettermas.signflow: 米游社接口响应疑似被 UA 拦截（HTTP %s），切换备用 UA 重试",
                    response.status_code,
                )
                continue
            break
        assert response is not None
        if response.status_code >= 500:
            raise SignError(
                f"米游社服务暂不可用（HTTP {response.status_code}）",
                code=ERR_NETWORK,
                retryable=True,
            )
        if response.status_code == 429:
            raise _RateLimited(
                "米游社接口限流（HTTP 429）",
                _parse_retry_after(response.headers.get("Retry-After")),
            )
        if response.status_code == 403:
            raise _RiskResponse(f"米游社接口拒绝请求（HTTP {response.status_code}）")
        text = response.text.strip()
        if not text:
            raise _RiskResponse("接口返回空响应，疑似触发风控")
        try:
            payload = response.json()
        except ValueError as exc:
            raise _RiskResponse("接口返回非 JSON 内容，疑似触发风控") from exc
        if not isinstance(payload, dict):
            raise _RiskResponse("接口返回格式异常")
        return payload, response

    async def _paced_request(
        self,
        client: httpx.AsyncClient,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | Callable[[], dict[str, str]],
        cookies: Mapping[str, str],
        content: str | None = None,
        pacer: _RequestPacer | None,
    ) -> tuple[dict[str, Any], httpx.Response]:
        """带请求节流与限流退避重试的游戏接口请求。

        - HTTP 429 优先等待 Retry-After，其次使用 2/4 秒指数退避 + 0–0.5 秒抖动；
        - retcode=-500004 同样视为限流，指数退避后重试；
        - 最多重试 2 次，等待超过 30 秒则直接放弃（与蛋挞启动器策略一致）。
        """

        retries = 0
        while True:
            if pacer is not None and not await pacer.wait():
                raise _RateLimitExhausted("米游社请求过于频繁，冷却等待超过 30 秒")
            request_headers = headers() if callable(headers) else dict(headers)
            try:
                payload, response = await self._request_json(
                    client,
                    method,
                    url,
                    headers=request_headers,
                    cookies=cookies,
                    content=content,
                )
            except _RateLimited as exc:
                wait = exc.retry_after
                if wait is None:
                    wait = float(2 << retries) + random.uniform(0, 0.5)
                if retries >= MAX_RATE_LIMIT_RETRIES or pacer is None or not pacer.defer(wait):
                    raise _RateLimitExhausted(
                        f"米游社接口限流（HTTP 429），重试 {retries} 次后仍未恢复"
                    ) from exc
                retries += 1
                continue
            if _retcode(payload) == RATE_LIMIT_RETCODE:
                wait = float(2 << retries) + random.uniform(0, 0.5)
                if retries >= MAX_RATE_LIMIT_RETRIES or pacer is None or not pacer.defer(wait):
                    raise _RateLimitExhausted("米游社接口限流（retcode=-500004），重试后仍未恢复")
                retries += 1
                continue
            return payload, response

    # ── 凭据刷新与持久化 ──

    def _persist_token(self, ctx: ProviderContext, new_token: str) -> str:
        merged = merge_cookie_update(str(ctx.account.MiyousheToken or ""), new_token)
        if merged != ctx.account.MiyousheToken:
            try:
                ctx.account.set_token("MiyousheToken", merged)
                if ctx.update_token is not None:
                    ctx.update_token("MiyousheToken", merged)
            except Exception:  # noqa: BLE001 - 回写失败不影响本轮已刷新的内存凭据
                logger.exception("bettermas.signflow: 米游社 Token 回写失败")
        return merged

    def _apply_cookie_token(self, state: MiyousheSession, value: str) -> None:
        state.cookies["cookie_token"] = value
        _ensure_aliases(state.cookies)
        state.token = build_cookie(state.cookies)

    async def _refresh_state(
        self,
        client: httpx.AsyncClient,
        ctx: ProviderContext,
        state: MiyousheSession,
    ) -> bool:
        """尝试用 stoken / cookie_token_v2 / ltoken 刷新 cookie_token。

        同一次签到运行内只尝试一次（单飞），后续角色再遇到登录失效直接按凭据失效处理。
        """

        if state.refresh_attempted:
            return False
        state.refresh_attempted = True
        cookies = dict(state.cookies)
        stoken = str(cookies.get("stoken") or "")
        mid = str(cookies.get("mid") or "")

        if stoken and mid:
            refreshed_cookies: dict[str, str] | None = None
            try:
                token, uid = await self._derive_cookie_token(
                    client, stoken, mid, state.uid, state.device_id
                )
                refreshed_cookies = {"cookie_token": token}
                if uid:
                    for key in ("stuid", "ltuid", "account_id", "login_uid"):
                        if not cookies.get(key):
                            cookies[key] = uid
            except _RefreshFailed:
                try:
                    refreshed_cookies = await self._exchange_web_cookies(
                        client, stoken, mid, state.uid, state.device_id
                    )
                except _RefreshFailed:
                    refreshed_cookies = None

            if refreshed_cookies:
                # 网页扫码链路返回的是 cookie_token_v2 / ltoken_v2 等 web 凭据，
                # 必须覆盖旧的 cookie_token，不能因为旧字段还在就优先取旧值。
                fresh_token = (
                    refreshed_cookies.get("cookie_token")
                    or refreshed_cookies.get("cookie_token_v2")
                )
                cookies.update(
                    {key: value for key, value in refreshed_cookies.items() if value}
                )
                if fresh_token:
                    cookies["cookie_token"] = fresh_token
                _ensure_aliases(cookies)
                new_token = build_cookie(cookies)
                state.cookies = cookies
                state.token = self._persist_token(ctx, new_token)
                return True

        if cookies.get("cookie_token_v2"):
            self._apply_cookie_token(state, str(cookies["cookie_token_v2"]))
            state.token = self._persist_token(ctx, state.token)
            return True
        if cookies.get("ltoken"):
            self._apply_cookie_token(state, str(cookies["ltoken"]))
            state.token = self._persist_token(ctx, state.token)
            return True
        return False

    async def _derive_cookie_token(
        self,
        client: httpx.AsyncClient,
        stoken: str,
        mid: str,
        stuid: str,
        device_id: str,
    ) -> tuple[str, str]:
        headers = base_headers()
        headers["x-rpc-device_id"] = default_device_id(stoken + mid)
        payload, _ = await self._request_json(
            client,
            "GET",
            PASSPORT_COOKIE_URL,
            headers=headers,
            cookies={"stoken": stoken, "mid": mid, "stuid": stuid},
        )
        code = _retcode(payload)
        if code != 0:
            raise _RefreshFailed(f"派生 cookie_token 失败：{_message(payload)}")
        data = payload.get("data")
        if not isinstance(data, dict):
            raise _RefreshFailed("派生 cookie_token 失败：返回数据格式异常")
        token = str(data.get("cookie_token") or "")
        if not token:
            raise _RefreshFailed("派生 cookie_token 失败：响应缺少 cookie_token")
        return token, str(data.get("uid") or "")

    def _qr_headers(self, device_id: str, body: str, cookie: str = "") -> dict[str, str]:
        headers = {
            "User-Agent": "Mozilla/5.0 miHoYoBBS/2.90.1 Capture/2.2.0",
            "Accept": "*/*",
            "Accept-Language": "zh-cn",
            "Content-Type": "application/json",
            "x-rpc-client_type": "2",
            "x-rpc-app_version": "2.90.1",
            "x-rpc-device_id": device_id,
            "x-rpc-device_name": "Xiaomi MI 6",
            "x-rpc-device_model": "MI 6",
            "x-rpc-sys_version": "12",
            "x-rpc-game_biz": "bbs_cn",
            "x-rpc-app_id": "bll8iq97cem8",
            "x-rpc-sdk_version": "2.90.1",
            "x-rpc-account_version": "2.90.1",
            "DS": _passport_ds(body),
        }
        if cookie:
            headers["Cookie"] = cookie
        return headers

    @staticmethod
    def _set_cookies(response: httpx.Response) -> dict[str, str]:
        result: dict[str, str] = {}
        get_list = getattr(response.headers, "get_list", None)
        raw_values = get_list("set-cookie") if callable(get_list) else []
        for raw in raw_values:
            pair = str(raw).split(";", 1)[0]
            if "=" not in pair:
                continue
            key, value = pair.split("=", 1)
            key, value = key.strip(), value.strip()
            if key and value:
                result[key] = value
        return result

    # ── 短信验证码登录（Passport App 短信链，共用 x-rpc-aigis 极验 v4） ──

    @staticmethod
    def _sms_headers(device_id: str, aigis: str = "") -> dict[str, str]:
        return {
            "x-rpc-aigis": str(aigis or ""),
            "x-rpc-app_version": PASSPORT_SMS_VERSION,
            "x-rpc-client_type": "2",
            "x-rpc-app_id": PASSPORT_APP_ID,
            "x-rpc-device_name": "Xiaomi MI 6",
            "x-rpc-device_id": device_id,
            "x-rpc-device_model": "MI 6",
            "x-rpc-sys_version": "12",
            "user-agent": (
                f"Mozilla/5.0 (Linux; Android 12) Mobile miHoYoBBS/{PASSPORT_SMS_VERSION}"
            ),
            "content-type": "application/json",
            "x-rpc-language": "zh-cn",
            "x-rpc-game_biz": "hk4e_cn",
            "referer": "https://user.miyoushe.com/",
        }

    async def send_login_sms(
        self, phone: str, device: str, verification: dict[str, Any] | str | None = None
    ) -> dict[str, Any]:
        phone_value = str(phone or "").strip()
        if not re.fullmatch(r"1[3-9]\d{9}", phone_value):
            raise ValueError("请输入有效的中国大陆手机号")
        aigis_header = ""
        if isinstance(verification, dict):
            aigis_header = str(verification.get("aigis") or "").strip()
        elif isinstance(verification, str):
            aigis_header = verification.strip()
        device_id = str(device or "").strip().upper() or str(uuid.uuid4()).upper()
        body = {
            "area_code": passport_rsa_encrypt("+86"),
            "mobile": passport_rsa_encrypt(phone_value),
        }
        async with self._client() as client:
            payload, response = await self._request_json(
                client,
                "POST",
                PASSPORT_LOGIN_CAPTCHA_URL,
                headers=self._sms_headers(device_id, aigis_header),
                content=json.dumps(body, separators=(",", ":")),
            )
            code = _retcode(payload)
            if code == 0:
                data = payload.get("data")
                action_type = str(data.get("action_type") or "") if isinstance(data, dict) else ""
                if not action_type:
                    raise ValueError("发送米游社短信验证码失败：接口未返回 action_type")
                return {
                    "message": "验证码已发送",
                    "actionType": action_type,
                    "aigis": aigis_header,
                }
            challenge = extract_aigis_challenge(response)
            if challenge:
                raise SmsCaptchaRequired("米游社发送验证码需要完成安全验证", challenge)
            raise ValueError(f"发送米游社短信验证码失败：{_message(payload)}")

    async def login_with_sms(
        self,
        phone: str,
        code: str,
        device: str,
        *,
        action_type: str = "",
        aigis: str = "",
    ) -> str:
        phone_value = str(phone or "").strip()
        action_type_value = str(action_type or "").strip()
        if not action_type_value:
            raise ValueError("米游社验证码会话已失效，请重新获取验证码")
        device_id = str(device or "").strip().upper() or str(uuid.uuid4()).upper()
        body = {
            "area_code": passport_rsa_encrypt("+86"),
            "mobile": passport_rsa_encrypt(phone_value),
            "action_type": action_type_value,
            "captcha": str(code or "").strip(),
        }
        async with self._client() as client:
            payload, response = await self._request_json(
                client,
                "POST",
                PASSPORT_LOGIN_BY_MOBILE_CAPTCHA_URL,
                headers=self._sms_headers(device_id, aigis),
                content=json.dumps(body, separators=(",", ":")),
            )
            if _retcode(payload) != 0:
                challenge = extract_aigis_challenge(response)
                if challenge:
                    raise SmsCaptchaRequired(
                        "米游社验证码登录需要完成安全验证，请重新获取验证码", challenge
                    )
                raise ValueError(f"米游社验证码登录失败：{_message(payload)}")
            data = payload.get("data")
            if not isinstance(data, dict):
                raise ValueError("米游社验证码登录返回数据格式无效")
            token_value = data.get("token")
            if isinstance(token_value, dict):
                stoken = str(token_value.get("token") or "").strip()
            else:
                stoken = str(token_value or data.get("stoken") or "").strip()
            user_info = data.get("user_info")
            user_info = user_info if isinstance(user_info, dict) else {}
            mid = str(user_info.get("mid") or data.get("mid") or "").strip()
            uid = str(
                user_info.get("aid")
                or data.get("aid")
                or user_info.get("uid")
                or data.get("uid")
                or ""
            ).strip()
            if not stoken or not mid or not uid:
                raise ValueError("米游社验证码登录未返回完整 stoken 凭据")
            cookie: dict[str, str] = {
                "stoken_v2": stoken,
                "stoken": stoken,
                "mid": mid,
                "stuid": uid,
                "ltuid": uid,
                "account_id": uid,
                "login_uid": uid,
                "ltuid_v2": uid,
                "account_id_v2": uid,
                "mid_v2": mid,
            }
            try:
                web = await self._exchange_web_cookies(client, stoken, mid, uid, device_id)
                for key, value in web.items():
                    if value:
                        cookie[key] = value
            except Exception:  # noqa: BLE001
                pass
            _ensure_aliases(cookie)
            return build_cookie(cookie)

    # ── 扫码登录（Passport App QR） ──

    @staticmethod
    def _passport_qr_headers(device: str, body: str) -> dict[str, str]:
        timestamp = str(int(time.time()))
        nonce = str(random.randint(100000, 200000))
        raw = f"salt={PASSPORT_APP_SALT}&t={timestamp}&r={nonce}&b={body}&q="
        digest = hashlib.md5(raw.encode("utf-8")).hexdigest()
        return {
            "x-rpc-app_id": PASSPORT_APP_ID,
            "x-rpc-client_type": "3",
            "x-rpc-device_id": device,
            "User-Agent": "Mozilla/5.0 miHoYoBBS/2.90.1 Capture/2.2.0",
            "Content-Type": "application/json",
            "x-rpc-app_version": PASSPORT_APP_VERSION,
            "x-rpc-sdk_version": PASSPORT_APP_VERSION,
            "x-rpc-account_version": PASSPORT_APP_VERSION,
            "x-rpc-game_biz": "bbs_cn",
            "DS": f"{timestamp},{nonce},{digest}",
        }

    async def create_qr_login(self) -> dict[str, Any]:
        device = str(uuid.uuid4()).upper()
        body = "{}"
        async with self._client() as client:
            payload, _ = await self._request_json(
                client,
                "POST",
                PASSPORT_APP_CREATE_QR_URL,
                headers=self._passport_qr_headers(device, body),
                content=body,
            )
        data = payload.get("data")
        if _retcode(payload) != 0 or not isinstance(data, dict) or not data.get("url") or not data.get("ticket"):
            raise SignError(
                f"创建米游社扫码登录失败：{_message(payload, '上游拒绝请求')}",
                code=ERR_PLATFORM,
                retryable=True,
            )
        return {"ticket": str(data["ticket"]), "qrUrl": str(data["url"]), "device": device}

    async def query_qr_login(self, ticket: str, device: str = "") -> dict[str, Any]:
        body = json.dumps({"ticket": ticket}, separators=(",", ":"))
        async with self._client() as client:
            payload, _ = await self._request_json(
                client,
                "POST",
                PASSPORT_APP_QUERY_QR_URL,
                headers=self._passport_qr_headers(device, body),
                content=body,
            )
            code = _retcode(payload)
            message = _message(payload, "")
            if code != 0:
                if str(code) == "-106" or any(m in message for m in ("过期", "失效", "无效")):
                    return {"status": "Expired", "message": message or "二维码已过期，请重新生成"}
                return {"status": "Error", "message": message or f"查询扫码状态失败（{code}）"}
            data = payload.get("data")
            if not isinstance(data, dict):
                return {"status": "Error", "message": "扫码状态响应格式无效"}
            status = str(data.get("status") or "")
            if status in ("Created", "Init"):
                return {"status": "Init", "message": ""}
            if status == "Scanned":
                return {"status": "Scanned", "message": ""}
            if status in ("Expired", "Canceled"):
                return {
                    "status": status,
                    "message": "二维码已过期，请重新生成" if status == "Expired" else "已取消扫码登录",
                }
            if status != "Confirmed":
                return {"status": "Error", "message": "收到未知扫码状态"}
            user_info = data.get("user_info")
            tokens = data.get("tokens")
            if not isinstance(user_info, dict) or not isinstance(tokens, list):
                return {"status": "Error", "message": "扫码确认响应缺少凭据信息"}
            uid = str(
                user_info.get("aid")
                or user_info.get("uid")
                or user_info.get("account_id")
                or ""
            ).strip()
            mid = str(user_info.get("mid") or "").strip()
            stoken_v2 = ""
            for item in tokens:
                if isinstance(item, dict) and str(item.get("token_type")) == "1":
                    stoken_v2 = str(item.get("token") or "").strip()
                    if stoken_v2:
                        break
            if not uid or not mid or not stoken_v2:
                return {"status": "Error", "message": "扫码确认成功但未取得完整 stoken 凭据"}
            cookie: dict[str, str] = {
                "stoken_v2": stoken_v2,
                "stoken": stoken_v2,
                "mid": mid,
                "stuid": uid,
                "ltuid": uid,
                "account_id": uid,
                "login_uid": uid,
                "ltuid_v2": uid,
                "account_id_v2": uid,
                "mid_v2": mid,
            }
            # 尽量补取网页 cookie_token，后续签到刷新链路也会自动补齐。
            try:
                web = await self._exchange_web_cookies(client, stoken_v2, mid, uid, device)
                for key, value in web.items():
                    if value:
                        cookie[key] = value
            except Exception:  # noqa: BLE001
                pass
            _ensure_aliases(cookie)
            return {
                "status": "Confirmed",
                "message": "",
                "tokenField": "MiyousheToken",
                "token": build_cookie(cookie),
            }

    async def _exchange_web_cookies(
        self,
        client: httpx.AsyncClient,
        stoken: str,
        mid: str,
        stuid: str,
        device_id: str,
    ) -> dict[str, str]:
        """用 stoken 模拟一次网页扫码确认，换取 web 侧 cookie_token。"""

        device = device_id or default_device_id(stoken + mid)
        auth_cookie = f"stoken={stoken}; mid={mid}; stuid={stuid}"
        body = "{}"
        payload, _ = await self._request_json(
            client,
            "POST",
            PASSPORT_WEB_CREATE_QR_URL,
            headers=self._qr_headers(device, body),
            content=body,
        )
        data = payload.get("data")
        ticket = str(data.get("ticket") or "") if isinstance(data, dict) else ""
        if _retcode(payload) != 0 or not ticket:
            raise _RefreshFailed("网页扫码创建失败，未取得 ticket")

        for url in (PASSPORT_APP_SCAN_QR_URL, PASSPORT_APP_CONFIRM_QR_URL):
            body = json.dumps({"ticket": ticket, "token_types": ["4"]}, separators=(",", ":"))
            payload, _ = await self._request_json(
                client,
                "POST",
                url,
                headers=self._qr_headers(device, body, auth_cookie),
                content=body,
            )
            if _retcode(payload) != 0:
                raise _RefreshFailed(f"网页扫码确认失败：{_message(payload)}")

        for _ in range(5):
            body = json.dumps({"ticket": ticket}, separators=(",", ":"))
            payload, response = await self._request_json(
                client,
                "POST",
                PASSPORT_WEB_QUERY_QR_URL,
                headers=self._qr_headers(device, body),
                content=body,
            )
            data = payload.get("data")
            status = str(data.get("status") or "") if isinstance(data, dict) else ""
            if status.lower() == "confirmed":
                cookies = self._set_cookies(response)
                if not (cookies.get("cookie_token") or cookies.get("cookie_token_v2")):
                    raise _RefreshFailed("网页扫码已确认，但未返回 cookie_token")
                return cookies
            await self._sleep(1.0)
        raise _RefreshFailed("网页扫码确认超时")

    # ── 角色列表 ──

    async def _fetch_roles(
        self,
        client: httpx.AsyncClient,
        state: MiyousheSession,
        *,
        pacer: _RequestPacer | None = None,
    ) -> list[dict[str, Any]]:
        def build_headers() -> dict[str, str]:
            headers = base_headers()
            headers["DS"] = generate_ds()
            headers["x-rpc-device_id"] = state.device_id
            return headers

        payload, _ = await self._paced_request(
            client,
            "GET",
            ROLES_URL,
            headers=build_headers,
            cookies=state.cookies,
            pacer=pacer,
        )
        code = _retcode(payload)
        if code == 1034:
            raise _RiskResponse("高频风控（retcode=1034）")
        if code != 0:
            message = _message(payload)
            if _looks_auth_error(code, message):
                raise _AuthExpired(message)
            raise SignError(
                f"获取米游社角色列表失败：{message}",
                code=ERR_PLATFORM,
                retryable=True,
            )

        data = payload.get("data")
        entries = data.get("list") if isinstance(data, dict) else []
        roles: list[dict[str, Any]] = []
        seen: set[tuple[str, str, str]] = set()

        def collect(items: Any) -> None:
            if not isinstance(items, list):
                return
            for item in items:
                if not isinstance(item, dict):
                    continue
                nested = item.get("list")
                if isinstance(nested, list):
                    collect(nested)
                    continue
                biz = str(item.get("game_biz") or "")
                if biz not in GAMES:
                    continue
                key = (biz, str(item.get("region") or ""), str(item.get("game_uid") or ""))
                if key in seen:
                    continue
                seen.add(key)
                roles.append(item)

        collect(entries)
        roles.sort(key=lambda r: GAME_ORDER.index(str(r["game_biz"])))
        return roles

    async def _roles_with_refresh(
        self,
        client: httpx.AsyncClient,
        ctx: ProviderContext,
        state: MiyousheSession,
        *,
        pacer: _RequestPacer | None = None,
    ) -> list[dict[str, Any]]:
        try:
            return await self._fetch_roles(client, state, pacer=pacer)
        except _AuthExpired:
            if await self._refresh_state(client, ctx, state):
                try:
                    return await self._fetch_roles(client, state, pacer=pacer)
                except _AuthExpired:
                    pass
            raise SignError(
                "米游社登录状态已失效，请更新 Token",
                code=ERR_AUTH,
                retryable=False,
            )

    # ── 游戏签到 ──

    async def _game_with_refresh(
        self,
        client: httpx.AsyncClient,
        ctx: ProviderContext,
        state: MiyousheSession,
        game: GameSpec,
        role: Mapping[str, Any],
        *,
        pacer: _RequestPacer | None = None,
    ) -> GameResult:
        try:
            return await self._sign_game(client, state, game, role, pacer=pacer)
        except _AuthExpired:
            if await self._refresh_state(client, ctx, state):
                try:
                    return await self._sign_game(client, state, game, role, pacer=pacer)
                except _AuthExpired:
                    pass
            raise SignError(
                "米游社登录状态已失效，请更新 Token",
                code=ERR_AUTH,
                retryable=False,
            )

    async def _sign_game(
        self,
        client: httpx.AsyncClient,
        state: MiyousheSession,
        game: GameSpec,
        role: Mapping[str, Any],
        *,
        pacer: _RequestPacer | None = None,
    ) -> GameResult:
        region = str(role.get("region") or "")
        game_uid = str(role.get("game_uid") or "")
        key = _role_key(game.id, game_uid)

        info = await self._fetch_sign_info(client, state, game, region, game_uid, pacer=pacer)
        if info is not None:
            # 首次绑定角色无法通过活动接口签到，需要用户先去米游社 App 手动绑定。
            if bool(info.get("first_bind")):
                return GameResult(
                    key=key,
                    name=game.name,
                    status=RESULT_FAILED,
                    reason="该角色尚未在米游社完成首次绑定，请先在米游社 App 手动绑定后再签到",
                )
            if bool(info.get("is_sign")):
                sign_day = _parse_sign_day(info.get("total_sign_day"))
                reward = (
                    await self._fetch_reward(client, state, game, sign_day, pacer=pacer)
                    if sign_day
                    else ""
                )
                return GameResult(
                    key=key,
                    name=game.name,
                    status=RESULT_ALREADY,
                    reward=reward,
                )

        body_obj = {"act_id": game.act_id, "region": region, "uid": game_uid}
        body = json.dumps(body_obj, separators=(",", ":"), ensure_ascii=False)

        def build_sign_headers() -> dict[str, str]:
            headers = base_headers()
            headers["DS"] = generate_ds(body=body)
            headers["x-rpc-device_id"] = state.device_id
            headers.update(game.extra_headers)
            return headers

        payload, _ = await self._paced_request(
            client,
            "POST",
            game.sign_url,
            headers=build_sign_headers,
            cookies=state.cookies,
            content=body,
            pacer=pacer,
        )

        code = _retcode(payload)
        message = _message(payload)
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}

        if code == 0:
            # 接口 retcode=0 但业务 success 非 0：通常要求完成游戏内验证码/安全验证。
            success_flag = _coerce_int(data.get("success"))
            if success_flag not in (None, 0):
                return GameResult(
                    key=key,
                    name=game.name,
                    status=RESULT_RISK,
                    reason="签到接口要求完成游戏内安全验证，请稍后在游戏内或米游社手动完成",
                )
            reward = ""
            award = data.get("award") if isinstance(data.get("award"), dict) else {}
            name = str(award.get("name") or "")
            if name:
                count = award.get("cnt", 1)
                reward = f"{name}x{count}"

            # 签到后二次复核：静默风控或接口假成功时 is_sign 仍会是 false。
            confirmed = await self._fetch_sign_info(
                client, state, game, region, game_uid, pacer=pacer
            )
            confirmed_signed = (
                confirmed.get("is_sign") if confirmed is not None else None
            )
            if not (
                confirmed_signed is True or _coerce_int(confirmed_signed) == 1
            ):
                return GameResult(
                    key=key,
                    name=game.name,
                    status=RESULT_FAILED,
                    reason="签到接口返回成功，但复核签到状态未确认成功，请稍后在米游社确认",
                )
            if not reward:
                new_day = _parse_sign_day(confirmed.get("total_sign_day"))
                if new_day <= 0 and info is not None:
                    new_day = _parse_sign_day(info.get("total_sign_day")) + 1
                reward = (
                    await self._fetch_reward(client, state, game, new_day, pacer=pacer)
                    if new_day > 0
                    else ""
                )
            return GameResult(
                key=key,
                name=game.name,
                status=RESULT_SUCCESS,
                reward=reward,
            )

        if code == -5003 or "请勿重复签到" in message:
            return GameResult(key=key, name=game.name, status=RESULT_ALREADY)

        if code == -100 or _looks_auth_error(code, message):
            raise _AuthExpired(message or "登录状态已失效")

        if data.get("gt") and data.get("challenge"):
            return GameResult(
                key=key,
                name=game.name,
                status=RESULT_RISK,
                reason="触发极验验证码，需人工验证",
            )

        if code == 1034:
            return GameResult(
                key=key,
                name=game.name,
                status=RESULT_RISK,
                reason="高频风控 (retcode=1034)，请稍后再试",
            )

        return GameResult(
            key=key,
            name=game.name,
            status=RESULT_FAILED,
            reason=message or f"签到失败（retcode={code}）",
        )

    async def _fetch_sign_info(
        self,
        client: httpx.AsyncClient,
        state: MiyousheSession,
        game: GameSpec,
        region: str,
        game_uid: str,
        *,
        pacer: _RequestPacer | None = None,
    ) -> dict[str, Any] | None:
        query = f"lang=zh-cn&act_id={game.act_id}&region={region}&uid={game_uid}"

        def build_headers() -> dict[str, str]:
            headers = base_headers()
            headers["DS"] = generate_ds(query=query)
            headers["x-rpc-device_id"] = state.device_id
            headers.update(game.extra_headers)
            return headers

        payload, _ = await self._paced_request(
            client,
            "GET",
            f"{game.info_url}?{query}",
            headers=build_headers,
            cookies=state.cookies,
            pacer=pacer,
        )
        code = _retcode(payload)
        if code == -100 or _looks_auth_error(code, _message(payload)):
            raise _AuthExpired(_message(payload))
        if code == 1034:
            raise _RiskResponse("高频风控（retcode=1034）")
        if code != 0:
            return None
        data = payload.get("data")
        return data if isinstance(data, dict) else None

    async def _fetch_reward(
        self,
        client: httpx.AsyncClient,
        state: MiyousheSession,
        game: GameSpec,
        sign_day: int,
        *,
        pacer: _RequestPacer | None = None,
    ) -> str:
        if sign_day < 1:
            return ""
        query = f"lang=zh-cn&act_id={game.act_id}"

        def build_headers() -> dict[str, str]:
            headers = base_headers()
            headers["DS"] = generate_ds(query=query)
            headers["x-rpc-device_id"] = state.device_id
            headers.update(game.extra_headers)
            return headers

        try:
            payload, _ = await self._paced_request(
                client,
                "GET",
                f"{game.home_url}?{query}",
                headers=build_headers,
                cookies=state.cookies,
                pacer=pacer,
            )
        except Exception:  # noqa: BLE001 - 奖励解析失败不影响签到结果
            return ""
        if _retcode(payload) != 0:
            return ""
        data = payload.get("data")
        if not isinstance(data, dict):
            return ""
        awards = data.get("awards")
        if not isinstance(awards, list) or sign_day > len(awards):
            return ""
        award = awards[sign_day - 1]
        if not isinstance(award, dict):
            return ""
        name = str(award.get("name") or "")
        if not name:
            return ""
        return f"{name}x{award.get('cnt', 1)}"

    # ── 米游币讨论区签到（可选阶段） ──

    @staticmethod
    def _today() -> str:
        return datetime.now(UTC8).strftime("%Y-%m-%d")

    def _coin_result_row(
        self,
        *,
        status: str,
        reward: str = "",
        reason: str = "",
    ) -> GameResult:
        return GameResult(
            key=f"{PLATFORM}:coin",
            name="米游币签到",
            status=status,
            reward=reward,
            reason=reason,
            optional=True,
        )

    async def _coin_result(
        self,
        client: httpx.AsyncClient,
        ctx: ProviderContext,
        state: MiyousheSession,
    ) -> GameResult | None:
        account = ctx.account
        if not ctx.coin_enabled:
            return None
        today = self._today()
        blocked_on = str(account.coin_blocked_on or "").strip()
        if blocked_on and blocked_on == today:
            return self._coin_result_row(
                status=RESULT_RISK,
                reason=(
                    "今日米游币讨论区签到已触发人机验证，已暂停自动重试。"
                    "请到米游社 App 完成社区签到/验证后，清除账号的「米游币待验证」标记再签到。"
                ),
            )

        if not state.stoken:
            return None
        if not state.cookie_token and not state.has_stoken_v2:
            return self._coin_result_row(
                status=RESULT_FAILED,
                reason="米游社凭据缺少 cookie_token 或 stoken_v2，无法执行米游币签到",
            )
        if state.has_stoken_v2 and not state.mid:
            return self._coin_result_row(
                status=RESULT_FAILED,
                reason="米游社凭据缺少 mid，无法执行米游币签到",
            )

        try:
            status, reward, reason = await self._run_coin_tasks(client, state)
        except _CoinVerification as exc:
            try:
                account.coin_blocked_on = today
                if ctx.mark_coin_blocked is not None:
                    ctx.mark_coin_blocked(today)
            except Exception:  # noqa: BLE001 - 标记写入失败不影响返回结果
                logger.exception("bettermas.signflow: 记录米游币待验证日期失败")
            return self._coin_result_row(
                status=RESULT_RISK,
                reason=str(exc),
            )
        except _CoinFailed as exc:
            return self._coin_result_row(status=RESULT_FAILED, reason=str(exc))
        except SignError as exc:
            return self._coin_result_row(status=RESULT_FAILED, reason=str(exc))
        except Exception as exc:  # noqa: BLE001 - 可选任务异常不影响游戏签到
            logger.exception("bettermas.signflow: 米游币签到内部异常")
            return self._coin_result_row(
                status=RESULT_FAILED,
                reason=f"米游币签到内部异常：{exc.__class__.__name__}",
            )
        return self._coin_result_row(status=status, reward=reward, reason=reason)

    @staticmethod
    def _bbs_ds(body: str = "") -> str:
        stamp = str(int(time.time()))
        nonce = str(100001 + secrets.randbelow(100000))
        if body:
            raw = f"salt={SALT_DATA}&t={stamp}&r={nonce}&b={body}&q="
        else:
            raw = f"salt={BBS_SALT}&t={stamp}&r={nonce}"
        return f"{stamp},{nonce},{hashlib.md5(raw.encode('utf-8')).hexdigest()}"

    def _bbs_headers(self, state: MiyousheSession, body: str, *, user_agent: str = BBS_UA) -> dict[str, str]:
        cookie = build_cookie(
            {key: value for key, value in state.cookies.items() if key != "login_ticket"}
        )
        headers = {
            "Accept": "application/json, text/plain, */*",
            "Accept-Encoding": "gzip",
            "Content-Type": "application/json; charset=UTF-8",
            "User-Agent": user_agent,
            "x-rpc-app_version": BBS_APP_VERSION,
            "x-rpc-client_type": "2",
            "x-rpc-device_id": state.device_id,
            "x-rpc-device_model": "Mi 10",
            "x-rpc-device_name": "Xiaomi Mi 10",
            "x-rpc-sys_version": "12",
            "x-rpc-channel": "miyousheluodi",
            "x-rpc-h265_supported": "1",
            "x-rpc-verify_key": "bll8iq97cem8",
            "x-rpc-csm_source": "discussion",
            "x-rpc-app_id": "bll8iq97cem8",
            "Referer": "https://app.mihoyo.com",
            "DS": self._bbs_ds(body),
            "Cookie": cookie,
        }
        if state.device_fp:
            headers["x-rpc-device_fp"] = state.device_fp
        return headers

    async def _bbs_request(
        self,
        client: httpx.AsyncClient,
        state: MiyousheSession,
        path: str,
        *,
        payload: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        body = "" if payload is None else json.dumps(dict(payload), separators=(",", ":"))
        method = "POST" if payload is not None else "GET"
        url = f"{BBS_API}{path}"
        response: httpx.Response | None = None
        for ua_index, user_agent in enumerate((BBS_UA, BBS_FALLBACK_UA)):
            retries = 0
            while True:
                try:
                    response = await client.request(
                        method,
                        url,
                        headers=self._bbs_headers(state, body, user_agent=user_agent),
                        content=body or None,
                        timeout=self._timeout,
                    )
                except httpx.HTTPError as exc:
                    raise SignError(
                        f"米游币网络请求失败：{exc.__class__.__name__}",
                        code=ERR_NETWORK,
                        retryable=True,
                    ) from exc
                if response.status_code != 429:
                    break
                wait = _parse_retry_after(response.headers.get("Retry-After"))
                if wait is None:
                    wait = float(2 << retries) + random.uniform(0, 0.5)
                if retries >= MAX_RATE_LIMIT_RETRIES or wait > RATE_LIMIT_MAX_WAIT:
                    raise _CoinFailed("米游币接口限流（HTTP 429），重试后仍未恢复，请稍后再试")
                retries += 1
                await self._sleep(wait)
            if ua_index == 0 and looks_like_ua_block(response):
                logger.info(
                    "bettermas.signflow: 米游币接口响应疑似被 UA 拦截（HTTP %s），切换备用 UA 重试",
                    response.status_code,
                )
                continue
            break
        assert response is not None
        # 与蛋挞启动器社区签到一致：HTTP 429 属于频率限制（已在上方退避重试），
        # 只有 HTTP 403、响应头 x-rpc-aigis 或 retcode 1028/1034 才需要人工完成验证。
        if response.status_code == 403 or (
            str(response.headers.get("x-rpc-aigis") or "").strip() not in ("", "{}")
        ):
            raise _CoinVerification("米游币讨论区签到触发人机验证，请到米游社 App 手动完成验证后重试")
        try:
            raw = response.json()
        except ValueError as exc:
            raise _CoinFailed("米游社接口返回非 JSON 内容，疑似被风控") from exc
        if not isinstance(raw, dict):
            raise _CoinFailed("米游社接口返回格式异常")
        code = _retcode(raw)
        if code in (0, 1008):
            data = raw.get("data")
            return data if isinstance(data, dict) else {}
        if code in (1028, 1034):
            raise _CoinVerification("米游币讨论区签到触发人机验证，请到米游社 App 手动完成验证后重试")
        message = _message(raw)
        raise _CoinFailed(f"米游社接口返回错误（retcode={code}）：{message}")

    @staticmethod
    def _mission_definitions(data: Any) -> list[Any]:
        if isinstance(data, list):
            return data
        if not isinstance(data, dict):
            raise _CoinFailed("米游社任务定义格式异常")
        merged: list[Any] = []
        for group in ("missions", "more_missions"):
            items = data.get(group)
            if isinstance(items, list):
                merged.extend(items)
        return merged

    @staticmethod
    def _mission_states(data: Any) -> list[Any]:
        if isinstance(data, list):
            return data
        if not isinstance(data, dict):
            raise _CoinFailed("米游社任务状态格式异常")
        items = data.get("states")
        if not isinstance(items, list):
            raise _CoinFailed("米游社任务状态格式异常")
        return items

    @staticmethod
    def _progress(value: Any) -> int | None:
        if value is None or value == "":
            return None
        try:
            number = int(str(value).strip())
        except (TypeError, ValueError):
            return None
        return number if number >= 0 else None

    def _coin_plan(self, definitions: Any, states: Any) -> dict[str, int]:
        state_items = self._mission_states(states)
        happened = 0
        claimed = False
        for item in state_items:
            if not isinstance(item, Mapping):
                continue
            if str(item.get("mission_key") or "") != _COIN_TASK_KEY:
                continue
            happened = self._progress(item.get("happened_times")) or 0
            claimed = bool(item.get("is_get_award"))
            break

        for item in self._mission_definitions(definitions):
            if not isinstance(item, Mapping):
                continue
            if str(item.get("mission_key") or "") != _COIN_TASK_KEY:
                continue
            threshold = self._progress(item.get("threshold"))
            if threshold is None or threshold < 1 or threshold > MAX_TASK_COUNT:
                continue
            return {_COIN_TASK_KEY: 0 if claimed else max(0, threshold - happened)}
        return {}

    async def _run_coin_tasks(
        self,
        client: httpx.AsyncClient,
        state: MiyousheSession,
    ) -> tuple[str, str, str]:
        definitions = await self._bbs_request(
            client, state, "/apihub/wapi/getMissions?point_sn=myb"
        )
        before = await self._bbs_request(
            client, state, "/apihub/wapi/getUserMissionsState?point_sn=myb"
        )
        remaining = self._coin_plan(definitions, before)
        if not remaining:
            raise _CoinFailed("未获取到米游币讨论区签到任务定义，请稍后重试")
        if not any(remaining.values()):
            return RESULT_ALREADY, "今日讨论区已签到", ""

        sign_count = int(remaining.get(_COIN_TASK_KEY, 0))
        if sign_count > 0:
            await self._sleep(random.uniform(1.0, 2.0))
        for gid in SIGN_GIDS[: max(0, min(sign_count, len(SIGN_GIDS)))]:
            try:
                await self._bbs_request(client, state, "/apihub/app/api/signIn", payload={"gids": gid})
            except _CoinVerification:
                raise
            except _CoinFailed as exc:
                logger.info("bettermas.signflow: 讨论区 %s 签到跳过：%s", gid, exc)
            await self._sleep(random.uniform(0.5, 1.0))

        after = await self._bbs_request(
            client, state, "/apihub/wapi/getUserMissionsState?point_sn=myb"
        )
        leftover = self._coin_plan(definitions, after)
        before_points = self._progress(
            before.get("already_received_points") if isinstance(before, Mapping) else None
        ) or 0
        after_points = self._progress(
            after.get("already_received_points") if isinstance(after, Mapping) else None
        ) or 0
        gained = max(0, after_points - before_points)
        if leftover.get(_COIN_TASK_KEY, 0):
            return RESULT_FAILED, "", "未完成：讨论区签到"
        reward = f"新增 {gained} 米游币" if gained else "讨论区签到完成"
        return RESULT_SUCCESS, reward, ""


__all__ = [
    "GAMES",
    "GAME_ORDER",
    "LABEL",
    "MiyousheProvider",
    "PLATFORM",
    "build_cookie",
    "build_session",
    "default_device_id",
    "generate_ds",
    "merge_cookie_update",
    "parse_cookie",
]