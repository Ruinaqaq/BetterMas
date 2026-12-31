"""森空岛签到 Provider：明日方舟 / 明日方舟：终末地 角色签到 + 扫码登录。

协议参考森空岛公开接口独立实现（MIT）。设备 ID 依赖鹰角网页端数美设备接口，
使用 ``pycryptodome`` 完成 DES / AES / RSA 加密；缺少该依赖时会在运行时给出明确提示。
"""

from __future__ import annotations

import asyncio
import base64
import gzip
import hashlib
import hmac
import inspect
import json
import logging
import re
import time
import uuid
import weakref
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib import parse as urlparse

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
    RATE_LIMIT_MAX_RETRIES,
    RATE_LIMIT_MAX_WAIT,
    SmsCaptchaRequired,
    async_client,
    rate_limit_delay,
)
from .base import ProviderContext

logger = logging.getLogger("bettermas.signflow.providers.skland")

PLATFORM = "skland"
LABEL = "森空岛"
UTC8 = timezone(timedelta(hours=8))
APP_CODE = "4ca99fa6b56cc2ba"
GAMES: dict[str, str] = {"arknights": "明日方舟", "endfield": "明日方舟：终末地"}

GRANT_CODE_URL = "https://as.hypergryph.com/user/oauth2/v2/grant"
CRED_CODE_URL = "https://zonai.skland.com/web/v1/user/auth/generate_cred_by_code"
REFRESH_URL = "https://zonai.skland.com/api/v1/auth/refresh"
BINDING_URL = "https://zonai.skland.com/api/v1/game/player/binding"
PLAYER_INFO_URL = "https://zonai.skland.com/api/v1/game/player/info"
ARKNIGHTS_SIGN_URL = "https://zonai.skland.com/api/v1/game/attendance"
ENDFIELD_SIGN_URL = "https://zonai.skland.com/web/v1/game/endfield/attendance"
SCAN_CREATE_URL = "https://as.hypergryph.com/general/v1/gen_scan/login"
SCAN_STATUS_URL = "https://as.hypergryph.com/general/v1/scan_status"
SCAN_TOKEN_URL = "https://as.hypergryph.com/user/auth/v1/token_by_scan_code"
PHONE_CODE_URL = "https://as.hypergryph.com/general/v1/send_phone_code"
PHONE_TOKEN_URL = "https://as.hypergryph.com/user/auth/v2/token_by_phone_code"

# 数美设备指纹公开配置（协议事实常量）
SM_CONFIG = {
    "organization": "UWXspnCCJN4sfYlNfqps",
    "appId": "default",
    "publicKey": (
        "MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQCmxMNr7n8ZeT0tE1R9j/mPixoinPkeM+k4VGIn/s0k7N5rJAfnZ0eMER"
        "+QhwFvshzo0LNmeUkpR8uIlU/GEVr8mN28sKmwd2gpygqj0ePnBmOW4v0ZVwbSYK+izkhVFk2V/doLoMbWy6b+UnA8mkjvg0i"
        "YWRByfRsK2gdl7llqCwIDAQAB"
    ),
    "apiHost": "fp-it.portal101.cn",
    "apiPath": "/deviceprofile/v4",
}
BROWSER_ENV = {
    "plugins": "MicrosoftEdgePDFPluginPortableDocumentFormatinternal-pdf-viewer1,MicrosoftEdgePDFViewermhjfbmdgcfjbbpaeojofohoefgiehjai1",
    "ua": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36 Edg/129.0.0.0",
    "canvas": "259ffe69",
    "timezone": -480,
    "platform": "Win32",
    "url": "https://www.skland.com/",
    "referer": "",
    "res": "1920_1080_24_1.25",
    "clientSize": "0_0_1080_1920_1920_1080_1920_1080",
    "status": "0011",
}
DES_RULE = {
    "appId": (1, "uy7mzc4h", "xx"),
    "box": (0, "", "jf"),
    "canvas": (1, "snrn887t", "yk"),
    "clientSize": (1, "cpmjjgsu", "zx"),
    "organization": (1, "78moqjfc", "dp"),
    "os": (1, "je6vk6t4", "pj"),
    "platform": (1, "pakxhcd2", "gm"),
    "plugins": (1, "v51m3pzl", "kq"),
    "pmf": (1, "2mdeslu3", "vw"),
    "protocol": (0, "", "protocol"),
    "referer": (1, "y7bmrjlc", "ab"),
    "res": (1, "whxqm2a7", "hf"),
    "rtype": (1, "x8o2h2bl", "lo"),
    "sdkver": (1, "9q3dcxp2", "sc"),
    "status": (1, "2jbrxxw4", "an"),
    "subVersion": (1, "eo3i2puh", "ns"),
    "svm": (1, "fzj3kaeh", "qr"),
    "time": (1, "q2t3odsk", "nb"),
    "timezone": (1, "1uv05lj5", "as"),
    "tn": (1, "x9nzj1bp", "py"),
    "trees": (1, "acfs0xo4", "pi"),
    "ua": (1, "k92crp1t", "bj"),
    "url": (1, "y95hjkoo", "cf"),
    "version": (0, "", "version"),
    "vpw": (1, "r9924ab5", "ca"),
}

# 森空岛签名接口的客户端档案：User-Agent 与 platform / vName(vCode) 必须成套一致。
# 主档为 iOS 客户端；备用档为旧版 Android 客户端头部（旧版参数校验宽松），
# 当响应疑似被 UA / 风控拦截时自动切换，避免把 UA 问题误判成凭据失效。
SIGNED_PROFILES: tuple[dict[str, str], ...] = (
    {
        "name": "ios-skland-1.21.0",
        "user_agent": "Skland/1.21.0 (com.hypergryph.skland; build:102100065; iOS 17.6.0; ) Alamofire/5.7.1",
        "platform": "1",
        "version": "1.21.0",
    },
    {
        "name": "android-skland-1.0.1",
        "user_agent": "Skland/1.0.1 (com.hypergryph.skland; build:100001014; Android 31; ) Okhttp/4.11.0",
        "platform": "1",
        "version": "1.0.1",
        "vcode": "100001014",
    },
)
# 网页端（换取 cred）的浏览器 UA 档案：Chrome 为主，BROWSER_ENV 的 Edge UA 兜底。
WEB_USER_AGENTS: tuple[str, ...] = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36",
    BROWSER_ENV["ua"],
)
# 数美设备指纹请求使用的浏览器 UA 档案；主 UA 必须与 BROWSER_ENV["ua"] 保持一致。
BROWSER_USER_AGENTS: tuple[str, ...] = (BROWSER_ENV["ua"], WEB_USER_AGENTS[0])
# 鹰角通行证接口 UA 档案：App WebView 为主，桌面浏览器 UA 兜底。
HYPERGRYPH_USER_AGENTS: tuple[str, ...] = (
    "Mozilla/5.0 (Linux; Android 12; SM-A5560 Build/V417IR; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/101.0.4951.61 Safari/537.36; SKLand/1.52.1",
    BROWSER_ENV["ua"],
)

_device_cache: tuple[str, float] | None = None
_device_lock: asyncio.Lock | None = None
_server_clock: tuple[float, float] | None = None
_SERVER_TTL = 300.0
_session_locks: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = (
    weakref.WeakKeyDictionary()
)
_fallback_session_lock: asyncio.Lock | None = None


def session_lock() -> asyncio.Lock:
    """森空岛签到与练度查询共用会话锁，避免并发刷新互相作废签名 Token。"""

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:  # pragma: no cover - 只会在无事件循环的异常调用路径触发
        loop = None
    if loop is None:
        global _fallback_session_lock
        if _fallback_session_lock is None:
            _fallback_session_lock = asyncio.Lock()
        return _fallback_session_lock
    lock = _session_locks.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _session_locks[loop] = lock
    return lock


def _server_now() -> float:
    if _server_clock is not None:
        server_time, sampled = _server_clock
        elapsed = time.monotonic() - sampled
        if 0 <= elapsed < _SERVER_TTL:
            return server_time + elapsed
    return time.time()


def _update_server_clock(response: httpx.Response, payload: dict[str, Any] | None = None) -> None:
    global _server_clock
    value: float | None = None
    if payload is not None:
        raw = payload.get("timestamp")
        if isinstance(raw, (int, float, str)) and not isinstance(raw, bool):
            try:
                candidate = float(raw)
                if 0 < candidate < 10_000_000_000:
                    value = candidate
            except (ValueError, OverflowError):
                pass
    if value is None:
        try:
            dt = parsedate_to_datetime(response.headers.get("Date", ""))
            if dt.tzinfo is not None:
                value = dt.timestamp()
        except (KeyError, ValueError, TypeError, OverflowError):
            value = None
    if value is not None:
        _server_clock = (value, time.monotonic())


async def _sync_server_time(client: httpx.AsyncClient) -> None:
    if _server_clock is not None and 0 <= time.monotonic() - _server_clock[1] < _SERVER_TTL:
        return
    try:
        response = await client.head(
            "https://zonai.skland.com/",
            headers={
                "Cache-Control": "no-cache",
                "User-Agent": SIGNED_PROFILES[0]["user_agent"],
            },
            timeout=5.0,
        )
        _update_server_clock(response)
    except httpx.HTTPError:
        pass


def _md5(text: str) -> str:
    return hashlib.md5(text.encode("utf-8")).hexdigest()


def _get_tn(obj: dict[str, Any]) -> str:
    parts: list[str] = []
    for key in sorted(obj):
        value = obj[key]
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            value = str(int(value * 10000))
        elif isinstance(value, dict):
            value = _get_tn(value)
        else:
            value = str(value)
        parts.append(value)
    return "".join(parts)


def _cipher_modules():
    try:
        from Crypto.Cipher import AES, DES, PKCS1_v1_5
        from Crypto.PublicKey import RSA
        from Crypto.Util.Padding import pad
    except Exception as exc:  # pragma: no cover - 依赖缺失时给出明确错误
        raise ValueError("森空岛签到需要 pycryptodome 依赖（Crypto 模块不可用）") from exc
    return AES, DES, PKCS1_v1_5, RSA, pad


def _rsa_encrypt(message: str, public_key: str) -> str:
    _, _, PKCS1_v1_5, RSA, _ = _cipher_modules()
    body = "\n".join(public_key[i : i + 64] for i in range(0, len(public_key), 64))
    key = RSA.import_key(f"-----BEGIN PUBLIC KEY-----\n{body}\n-----END PUBLIC KEY-----")
    encrypted = PKCS1_v1_5.new(key).encrypt(message.encode("utf-8"))
    return base64.b64encode(encrypted).decode()


def _des_encrypt(message: str, key: str) -> str:
    _, DES, _, _, _ = _cipher_modules()
    key_bytes = key.encode("utf-8")[:8].ljust(8, b"\0")
    data = message.encode("utf-8")
    while len(data) % 8 != 0:
        data += b"\0"
    return base64.b64encode(DES.new(key_bytes, DES.MODE_ECB).encrypt(data)).decode()


def _aes_encrypt(message: str, key: str) -> str:
    AES, _, _, _, pad = _cipher_modules()
    key_bytes = key.encode("utf-8")[:16].ljust(16, b"\0")
    cipher = AES.new(key_bytes, AES.MODE_CBC, b"0102030405060708")
    return cipher.encrypt(pad(message.encode("utf-8"), AES.block_size)).hex()


def _gzip_object(obj: dict[str, Any]) -> str:
    raw = json.dumps(obj, separators=(", ", ": "))
    compressed = bytearray(gzip.compress(raw.encode("utf-8")))
    if len(compressed) > 9:
        compressed[9] = 19
    return base64.b64encode(bytes(compressed)).decode()


def _device_profile_body(browser_ua: str) -> dict[str, Any]:
    """按数美 web 协议构造设备指纹请求体；browser_ua 需与 HTTP 请求头 UA 保持一致。"""

    uid = str(uuid.uuid4())
    pri_id = _md5(uid)[:16]
    ep = _rsa_encrypt(uid, SM_CONFIG["publicKey"])
    now_local = time.localtime()
    stamp = time.strftime("%Y%m%d%H%M%S", now_local)
    v = f"{stamp}{_md5(str(uuid.uuid4()))}00"
    smid = f"{v}{_md5('smsk_web_' + v)[:14]}0"
    browser = dict(BROWSER_ENV)
    browser.update(
        {
            "ua": browser_ua,
            "vpw": str(uuid.uuid4()),
            "svm": int(time.time() * 1000),
            "trees": str(uuid.uuid4()),
            "pmf": int(time.time() * 1000),
        }
    )
    target: dict[str, Any] = {
        **browser,
        "protocol": 102,
        "organization": SM_CONFIG["organization"],
        "appId": SM_CONFIG["appId"],
        "os": "web",
        "version": "3.0.0",
        "sdkver": "3.0.0",
        "box": "",
        "rtype": "all",
        "smid": smid,
        "subVersion": "1.0.0",
        "time": 0,
    }
    target["tn"] = _md5(_get_tn(target))
    encoded: dict[str, Any] = {}
    for key, value in target.items():
        rule = DES_RULE.get(key)
        if rule is None:
            encoded[key] = value
        elif rule[0] == 1:
            encoded[rule[2]] = _des_encrypt(str(value), rule[1])
        else:
            encoded[rule[2]] = value
    return {
        "appId": "default",
        "compress": 2,
        "data": _aes_encrypt(_gzip_object(encoded), pri_id),
        "encode": 5,
        "ep": ep,
        "organization": SM_CONFIG["organization"],
        "os": "web",
    }


async def _device_id(client: httpx.AsyncClient, *, force: bool = False) -> str:
    global _device_cache, _device_lock
    if _device_lock is None:
        _device_lock = asyncio.Lock()
    if not force and _device_cache is not None and time.time() - _device_cache[1] < 3600:
        return _device_cache[0]
    async with _device_lock:
        if not force and _device_cache is not None and time.time() - _device_cache[1] < 3600:
            return _device_cache[0]
        url = f"https://{SM_CONFIG['apiHost']}{SM_CONFIG['apiPath']}"
        payload: dict[str, Any] = {}
        for ua_index, browser_ua in enumerate(BROWSER_USER_AGENTS):
            body = _device_profile_body(browser_ua)
            # 设备指纹里的 ua 字段必须与 HTTP 头保持一致；裸 httpx 默认 UA 容易被数美判成机器流量
            headers = {
                "Content-Type": "application/json",
                "User-Agent": browser_ua,
                "Referer": "https://www.skland.com/",
                "Origin": "https://www.skland.com",
            }
            try:
                for delay in (0.0, 1.0, 2.0):
                    if delay:
                        await asyncio.sleep(delay)
                    response = await _send_with_rate_limit(
                        lambda headers=headers: client.post(url, json=body, headers=headers)
                    )
                    payload = _decode_json_object(response)
                    if payload.get("code") != 1901:
                        break
            except _RateLimitError:
                # HTTP 429 已在 _send_with_rate_limit 退避重试过，仍限流时直接上抛，
                # 不能当成“响应无法解析”去切换浏览器 UA 重试。
                raise
            except ValueError:
                if ua_index + 1 >= len(BROWSER_USER_AGENTS):
                    raise
                payload = {}
                logger.info("bettermas.signflow: 森空岛设备验证响应无法解析，切换浏览器 UA 重试")
                continue
            if payload.get("code") == 1100:
                break
            if ua_index + 1 < len(BROWSER_USER_AGENTS):
                # 非 1100 可能是浏览器 UA 与设备指纹不匹配被风控：换备用浏览器 UA 再试
                logger.info(
                    "bettermas.signflow: 森空岛设备验证未通过（错误码 %s），切换浏览器 UA 重试",
                    payload.get("code", "未知"),
                )
        if payload.get("code") != 1100:
            raise SignError(
                f"森空岛设备验证失败（错误码 {payload.get('code', '未知')}），请稍后重试",
                code=ERR_CAPTCHA,
                retryable=True,
            )
        detail = payload.get("detail")
        device = detail.get("deviceId") if isinstance(detail, dict) else None
        if not isinstance(device, str) or not device.strip():
            raise SignError("森空岛设备验证服务返回的设备 ID 无效", code=ERR_PLATFORM)
        value = f"B{device}"
        _device_cache = (value, time.time())
        return value


def _decode_json_object(response: httpx.Response) -> dict[str, Any]:
    """只解码 JSON 对象，不校验业务状态码（设备验证 / 扫码状态接口状态码非 0）。"""

    if response.status_code == 429:
        raise _RateLimitError("森空岛接口触发限流（HTTP 429），请稍后再试")
    try:
        payload = response.json()
    except (ValueError, UnicodeError) as exc:
        raise ValueError("森空岛接口响应解码失败，请检查系统代理/TUN、DNS 设置或稍后重试") from exc
    if not isinstance(payload, dict):
        raise ValueError("森空岛接口响应格式异常")
    return payload


def _json_object(response: httpx.Response, *, allow_already: bool = False) -> dict[str, Any]:
    payload = _decode_json_object(response)
    code = payload.get("code", payload.get("status"))
    if code is None:
        raise ValueError("森空岛接口响应缺少状态信息")
    if allow_already and is_already_signed(payload):
        return payload
    if not response.is_success or str(code) not in ("0", "200"):
        message = str(payload.get("message") or payload.get("msg") or "").strip()
        # 森空岛用 code 10000（message 为泛化的“请求异常”）表示 signToken 已失效，
        # 10002 表示 cred 本身失效；两者都应走续期/重签流程，而不是当成普通失败。
        if str(code) in _AUTH_EXPIRED_CODES:
            raise _AuthExpired(
                message or "森空岛登录凭据已失效",
                relogin=_AUTH_EXPIRED_CODES[str(code)],
            )
        if any(marker in message for marker in ("登录已过期", "登录失效", "凭据已失效", "未登录", "重新登录")):
            raise _AuthExpired(message or "森空岛登录凭据已失效")
        raise ValueError(f"森空岛接口请求失败：{message or f'HTTP {response.status_code}'}")
    return payload


# code -> 是否需要重新换取 cred（True 表示续期 token 无法恢复，需用 OAuth Token 重签）
_AUTH_EXPIRED_CODES: dict[str, bool] = {"10000": False, "10002": True}


class _AuthExpired(ValueError):
    def __init__(self, message: str, *, relogin: bool = False) -> None:
        super().__init__(message)
        self.relogin = relogin


class _RateLimitError(ValueError):
    """HTTP 429 限流耗尽：不是响应解析失败，也不是 UA 风控信号。"""


def is_already_signed(payload: dict[str, Any]) -> bool:
    message = str(payload.get("message") or "")
    return str(payload.get("code")) == "10001" or any(
        marker in message for marker in ("请勿重复签到", "Please do not sign in again!")
    )


def _ua_suspicion(
    response: httpx.Response, payload: Any, *, include_business: bool = False
) -> str:
    """响应是否疑似由 User-Agent / 风控拦截触发（值得换一套 UA 档案重试）。

    非 JSON（HTML 拦截页 / 空响应）与 403 / 5xx 一律视为疑似拦截；
    HTTP 429 是频率限制而非 UA 风控，由 ``_send_with_rate_limit`` 先退避重试，
    不参与 UA 档案切换。``include_business=True`` 时额外把业务层的“请求异常”
    (code 10000) 视作疑似拦截，用于鹰角通行证 / 网页端这类没有签名凭据语义的接口。
    """

    if response.status_code == 429:
        return ""
    if not isinstance(payload, dict):
        return f"HTTP {response.status_code} 非 JSON 响应"
    if response.status_code == 403 or response.status_code >= 500:
        return f"HTTP {response.status_code}"
    if not include_business or is_already_signed(payload):
        return ""
    code = str(payload.get("code", payload.get("status")))
    message = str(payload.get("message") or payload.get("msg") or "").strip()
    if code == "10000" or "请求异常" in message:
        return message or "请求异常"
    return ""


class _UaState:
    """本次会话当前生效的森空岛签名请求 UA 档案下标；切换后沿用到后续请求。"""

    __slots__ = ("index",)

    def __init__(self, index: int = 0) -> None:
        self.index = max(0, min(int(index), len(SIGNED_PROFILES) - 1))


async def _send_with_rate_limit(
    send: Callable[[], Awaitable[httpx.Response]],
    *,
    sleep: Callable[[float], Any] | None = None,
) -> httpx.Response:
    """发送一次请求；HTTP 429 是频率限制而非 UA 风控，先按 Retry-After / 指数退避重试。

    重试次数用尽或单次等待超过上限时返回最后一次 429 响应，由调用方转成明确错误。
    """

    waiter = sleep or asyncio.sleep
    response: httpx.Response | None = None
    for attempt in range(RATE_LIMIT_MAX_RETRIES + 1):
        response = await send()
        if response.status_code != 429:
            return response
        if attempt >= RATE_LIMIT_MAX_RETRIES:
            return response
        wait = rate_limit_delay(response, attempt)
        if wait > RATE_LIMIT_MAX_WAIT:
            return response
        logger.info("bettermas.signflow: 森空岛接口触发 HTTP 429 限流，等待 %.1f 秒后重试", wait)
        result = waiter(wait)
        if inspect.isawaitable(result):
            await result
    assert response is not None
    return response


def parse_credential(raw: str | dict[str, Any]) -> dict[str, str]:
    if isinstance(raw, dict):
        payload: dict[str, Any] = raw
    else:
        value = str(raw or "").strip()
        if value[:1] not in {"{", "[", '"'}:
            return {"oauthToken": value, "token": "", "cred": "", "userId": ""}
        try:
            parsed = json.loads(value)
        except ValueError as exc:
            raise ValueError("森空岛凭据不是有效 JSON") from exc
        if isinstance(parsed, str):
            return {"oauthToken": parsed.strip(), "token": "", "cred": "", "userId": ""}
        if not isinstance(parsed, dict):
            raise ValueError("森空岛凭据格式无效")
        payload = parsed
    data = payload.get("data")
    if isinstance(data, dict) and isinstance(data.get("content"), str):
        payload = {"oauthToken": data["content"], **payload}
    cred = str(payload.get("cred") or "").strip()
    token = str(
        payload.get("signToken")
        or payload.get("sign_token")
        or (payload.get("token") if cred else "")
        or ""
    ).strip()
    oauth = str(
        payload.get("oauthToken")
        or payload.get("oauth_token")
        or payload.get("accessToken")
        or payload.get("access_token")
        or (payload.get("token") if not cred else "")
        or ""
    ).strip()
    user_id = str(payload.get("userId") or payload.get("uid") or "").strip()
    return {"oauthToken": oauth, "token": token, "cred": cred, "userId": user_id}


def serialize_credential(cred: dict[str, Any]) -> str:
    normalized = parse_credential(cred)
    if not normalized["cred"] and not normalized["token"]:
        return normalized["oauthToken"]
    payload = {
        key: normalized[src]
        for key, src in (
            ("oauthToken", "oauthToken"),
            ("token", "token"),
            ("cred", "cred"),
            ("userId", "userId"),
        )
        if normalized[src]
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _hypergryph_headers(device_id: str = "", user_agent: str | None = None) -> dict[str, str]:
    headers = {
        "Content-Type": "application/json",
        "User-Agent": user_agent or HYPERGRYPH_USER_AGENTS[0],
        "x-requested-with": "com.hypergryph.skland",
    }
    if device_id:
        headers["dId"] = device_id
    return headers


def _hypergryph_header_variants(device_id: str = "") -> list[dict[str, str]]:
    """鹰角通行证接口的多套请求头：App WebView UA 为主，桌面浏览器 UA 兜底。"""

    variants = [_hypergryph_headers(device_id)]
    fallback = {
        "Content-Type": "application/json",
        "User-Agent": HYPERGRYPH_USER_AGENTS[1],
        "Referer": "https://www.skland.com/",
        "Origin": "https://www.skland.com",
    }
    if device_id:
        fallback["dId"] = device_id
    variants.append(fallback)
    return variants


def _credential_headers(
    cred: str, token: str = "", profile: dict[str, str] | None = None
) -> dict[str, str]:
    active = profile or SIGNED_PROFILES[0]
    headers = {
        "cred": cred,
        "User-Agent": active["user_agent"],
        "Accept-Encoding": "gzip",
        "Connection": "keep-alive",
        "Content-Type": "application/json",
    }
    if active.get("vcode"):
        headers["vCode"] = active["vcode"]
    if token:
        headers["token"] = token
    return headers


def signed_headers(
    sign_token: str,
    *,
    path: str,
    body_or_query: str,
    device_id: str,
    headers: dict[str, str],
    platform: str = "1",
    version: str = "1.21.0",
) -> dict[str, str]:
    timestamp = str(int(_server_now()) - 2)
    sign_fields = {
        "platform": platform,
        "timestamp": timestamp,
        "dId": device_id,
        "vName": version,
    }
    text = path + body_or_query + timestamp + json.dumps(sign_fields, separators=(",", ":"))
    digest = hashlib.md5(
        hmac.new(sign_token.encode("utf-8"), text.encode("utf-8"), hashlib.sha256)
        .hexdigest()
        .encode("utf-8")
    ).hexdigest()
    result = dict(headers)
    result.update(sign_fields)
    result["sign"] = digest
    result.pop("token", None)
    return result


async def _post_with_ua_fallback(
    client: httpx.AsyncClient,
    url: str,
    *,
    json_body: dict[str, Any],
    header_variants: list[dict[str, str]],
    sleep: Callable[[float], Any] | None = None,
    allow_ua_fallback: bool = True,
) -> httpx.Response:
    """POST 到鹰角通行证接口；HTTP 429 先退避重试，疑似被 UA / 风控拦截时换下一套请求头重试。

    短信发送等非幂等接口传入 ``allow_ua_fallback=False``：5xx/空响应可能代表上游已处理
    请求，自动切换 UA 再 POST 会导致重复发短信。
    """

    if not allow_ua_fallback:
        header_variants = header_variants[:1]
    response: httpx.Response | None = None
    for index, headers in enumerate(header_variants):
        response = await _send_with_rate_limit(
            lambda headers=headers: client.post(url, json=json_body, headers=headers),
            sleep=sleep,
        )
        try:
            payload: Any = response.json()
        except (ValueError, UnicodeError):
            payload = None
        reason = _ua_suspicion(response, payload, include_business=True)
        if not reason or index == len(header_variants) - 1:
            return response
        logger.info(
            "bettermas.signflow: 鹰角通行证接口 %s 响应疑似被 UA/风控拦截（%s），切换 UA 重试",
            urlparse.urlparse(url).path,
            reason,
        )
    assert response is not None
    return response


async def _get_with_ua_fallback(
    client: httpx.AsyncClient,
    url: str,
    *,
    params: dict[str, str],
    sleep: Callable[[float], Any] | None = None,
) -> httpx.Response:
    """GET 到鹰角通行证接口；HTTP 429 先退避重试，疑似被 UA / 风控拦截时换下一套请求头重试。"""

    variants = _hypergryph_header_variants()
    response: httpx.Response | None = None
    for index, headers in enumerate(variants):
        response = await _send_with_rate_limit(
            lambda headers=headers: client.get(url, params=params, headers=headers),
            sleep=sleep,
        )
        try:
            payload: Any = response.json()
        except (ValueError, UnicodeError):
            payload = None
        reason = _ua_suspicion(response, payload)
        if not reason or index == len(variants) - 1:
            return response
        logger.info(
            "bettermas.signflow: 鹰角通行证接口 %s 响应疑似被 UA/风控拦截（%s），切换 UA 重试",
            urlparse.urlparse(url).path,
            reason,
        )
    assert response is not None
    return response


async def _signed_request(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    credential: dict[str, str],
    device: str,
    *,
    body: dict[str, Any] | None = None,
    extra_headers: dict[str, str] | None = None,
    allow_already: bool = False,
    timeout: float = 30.0,
    ua_state: _UaState | None = None,
    sleep: Callable[[float], Any] | None = None,
) -> dict[str, Any]:
    """发起森空岛签名请求。

    HTTP 429 是频率限制而非 UA 风控：先按 Retry-After / 指数退避重试，不切换 UA 档案；
    响应疑似被 UA / 风控拦截（非 JSON、403、5xx）时再切换备用档案重试。
    """

    await _sync_server_time(client)
    parsed = urlparse.urlparse(url)
    body_text = json.dumps(body) if body else ""
    state = ua_state if ua_state is not None else _UaState()
    response: httpx.Response | None = None
    payload: Any = None
    for index in range(state.index, len(SIGNED_PROFILES)):
        profile = SIGNED_PROFILES[index]

        def build_headers(profile: dict[str, str] = profile) -> dict[str, str]:
            # 每次发送（含 429 退避重试）都重新生成带时间戳的签名头，避免等待后签名过期
            headers = signed_headers(
                credential["token"],
                path=parsed.path,
                body_or_query=parsed.query or body_text,
                device_id=device,
                headers=_credential_headers(
                    credential["cred"], credential["token"], profile=profile
                ),
                platform=profile["platform"],
                version=profile["version"],
            )
            if extra_headers:
                headers.update(extra_headers)
            return headers

        response = await _send_with_rate_limit(
            lambda build_headers=build_headers: client.request(
                method,
                url,
                headers=build_headers(),
                content=body_text.encode("utf-8") if body_text else None,
                timeout=timeout,
            ),
            sleep=sleep,
        )
        if response.status_code == 429:
            raise _RateLimitError("森空岛接口触发限流（HTTP 429），请稍后再试")
        try:
            payload = response.json()
        except (ValueError, UnicodeError):
            payload = None
        reason = _ua_suspicion(response, payload)
        if not reason or index == len(SIGNED_PROFILES) - 1:
            state.index = index
            if reason and not isinstance(payload, dict):
                raise ValueError(
                    f"森空岛接口请求失败：HTTP {response.status_code}（疑似被风控拦截，已尝试切换 UA 档案）"
                )
            return _json_object(response, allow_already=allow_already)
        logger.info(
            "bettermas.signflow: 森空岛 %s %s 疑似被 UA/风控拦截（%s），切换 UA 档案 %s 重试",
            method,
            parsed.path,
            reason,
            SIGNED_PROFILES[index + 1]["name"],
        )
    raise AssertionError("森空岛签名请求未发出")


async def _grant_code(
    client: httpx.AsyncClient,
    oauth_token: str,
    device_id: str,
    *,
    sleep: Callable[[float], Any] | None = None,
) -> str:
    response = await _post_with_ua_fallback(
        client,
        GRANT_CODE_URL,
        json_body={"appCode": APP_CODE, "token": oauth_token, "type": 0},
        header_variants=_hypergryph_header_variants(device_id),
        sleep=sleep,
    )
    data = _json_object(response)
    payload = data.get("data")
    if str(data.get("status")) not in ("0", "200") or not isinstance(payload, dict) or not payload.get("code"):
        raise ValueError(f"获得森空岛认证代码失败：{data.get('msg') or data.get('message') or '上游拒绝请求'}")
    return str(payload["code"])


async def _cred_by_code(
    client: httpx.AsyncClient,
    code: str,
    device_id: str,
    *,
    sleep: Callable[[float], Any] | None = None,
) -> dict[str, Any]:
    response: httpx.Response | None = None
    for index, user_agent in enumerate(WEB_USER_AGENTS):
        def build_headers(user_agent: str = user_agent) -> dict[str, str]:
            # timestamp 参与签名校验，每次发送（含 429 重试）都重新取服务器时间
            return {
                "content-type": "application/json",
                "user-agent": user_agent,
                "referer": "https://www.skland.com/",
                "origin": "https://www.skland.com",
                "dId": device_id,
                "platform": "3",
                "timestamp": str(int(_server_now())),
                "vName": "1.0.0",
            }

        response = await _send_with_rate_limit(
            lambda build_headers=build_headers: client.post(
                CRED_CODE_URL, json={"code": code, "kind": 1}, headers=build_headers()
            ),
            sleep=sleep,
        )
        try:
            candidate: Any = response.json()
        except (ValueError, UnicodeError):
            candidate = None
        reason = _ua_suspicion(response, candidate, include_business=True)
        if not reason or index == len(WEB_USER_AGENTS) - 1:
            break
        logger.info(
            "bettermas.signflow: 森空岛换取 cred 疑似被 UA/风控拦截（%s），切换浏览器 UA 重试",
            reason,
        )
    assert response is not None, "森空岛换取 cred 请求未发出"
    payload = _json_object(response)
    data = payload.get("data")
    if not isinstance(data, dict) or not data.get("token") or not data.get("cred"):
        raise ValueError("获得森空岛 cred 响应格式无效")
    _update_server_clock(response, payload)
    return data


async def _refresh_sign_token(
    client: httpx.AsyncClient,
    cred: str,
    timeout: float,
    *,
    sleep: Callable[[float], Any] | None = None,
) -> tuple[httpx.Response, dict[str, Any]]:
    """用 cred 刷新 signToken（不需要签名或 dId）。

    HTTP 429 先退避重试（不切换 UA 档案）；疑似被 UA / 风控拦截时再切换档案重试。
    """

    response: httpx.Response | None = None
    for index, profile in enumerate(SIGNED_PROFILES):
        response = await _send_with_rate_limit(
            lambda profile=profile: client.get(
                REFRESH_URL,
                headers=_credential_headers(cred, profile=profile),
                timeout=timeout,
            ),
            sleep=sleep,
        )
        try:
            body: Any = response.json()
        except (ValueError, UnicodeError):
            body = None
        reason = _ua_suspicion(response, body)
        if not reason or index == len(SIGNED_PROFILES) - 1:
            break
        logger.info(
            "bettermas.signflow: 森空岛刷新 signToken 疑似被 UA/风控拦截（%s），切换 UA 档案 %s 重试",
            reason,
            SIGNED_PROFILES[index + 1]["name"],
        )
    assert response is not None, "森空岛刷新 signToken 请求未发出"
    data = _json_object(response)
    payload = data.get("data")
    if not isinstance(payload, dict) or not payload.get("token"):
        raise ValueError("森空岛凭据刷新响应无效")
    return response, data


class SklandProvider:
    name = PLATFORM
    label = LABEL

    def __init__(
        self,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 30.0,
        sleep=asyncio.sleep,
        proxy: str | None = None,
    ) -> None:
        self._transport = transport
        self._timeout = timeout
        self._sleep = sleep
        self._proxy = proxy

    @property
    def game_options(self) -> list[dict[str, str]]:
        return [
            {"id": key, "name": name, "key": f"{PLATFORM}:{key}"}
            for key, name in GAMES.items()
        ]

    def build_targets(self, account: AccountRecord) -> list[Target]:
        if not str(account.SklandToken or "").strip():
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
        async with session_lock():
            return await self._sign_locked(ctx)

    async def _sign_locked(self, ctx: ProviderContext) -> Outcome:
        raw = str(ctx.account.SklandToken or "").strip()
        if not raw:
            raise SignError("未配置森空岛 Token", code=ERR_AUTH, retryable=False)
        enabled = [key for key in GAMES if ctx.account.switch(f"{PLATFORM}:{key}", True)]
        if not enabled:
            return Outcome(
                results=[
                    GameResult(
                        key=PLATFORM,
                        name=LABEL,
                        status=RESULT_SKIPPED,
                        reason="已关闭森空岛全部游戏的签到",
                    )
                ]
            )
        try:
            async with async_client(
                transport=self._transport, timeout=self._timeout, proxy=self._proxy
            ) as client:
                credential = parse_credential(raw)
                if not credential["cred"] or not credential["token"]:
                    if not credential["oauthToken"]:
                        raise ValueError("森空岛凭据缺少 OAuth Token 或 cred/token")
                    device = await _device_id(client)
                    credential = await self._issue_credential(
                        client, device, credential["oauthToken"]
                    )
                await _sync_server_time(client)
                device = await _device_id(client)
                results, credential = await self._run_with_recovery(
                    client, device, credential, enabled
                )
                serialized = serialize_credential(credential)
                if ctx.update_token and serialized and serialized != raw:
                    ctx.update_token("SklandToken", serialized)
                return Outcome(results=results)
        except SignError:
            raise
        except _AuthExpired as exc:
            message = str(exc).strip() or "森空岛登录凭据已失效"
            if not any(
                marker in message
                for marker in ("登录已过期", "登录失效", "凭据已失效", "未登录", "重新登录")
            ):
                message = f"森空岛登录凭据已失效，请重新登录（{message}）"
            raise SignError(message, code=ERR_AUTH, retryable=False) from exc
        except httpx.HTTPError as exc:
            raise SignError(f"森空岛网络请求失败：{exc.__class__.__name__}", code=ERR_NETWORK) from exc
        except Exception as exc:  # noqa: BLE001
            if isinstance(exc, ValueError):
                raise SignError(f"森空岛签到失败：{exc}", code=ERR_PLATFORM, retryable=True) from exc
            logger.exception("bettermas.signflow: 森空岛签到内部异常")
            raise SignError(f"森空岛签到内部异常：{exc.__class__.__name__}", code=ERR_PLATFORM) from exc

    async def _issue_credential(
        self, client: httpx.AsyncClient, device: str, oauth_token: str
    ) -> dict[str, str]:
        """用 OAuth Token 重新走 grant + generate_cred_by_code，换取新的 cred/token。"""

        grant = await _grant_code(client, oauth_token, device, sleep=self._sleep)
        cred_data = await _cred_by_code(client, grant, device, sleep=self._sleep)
        return parse_credential(
            {
                "oauthToken": oauth_token,
                "token": cred_data.get("token"),
                "cred": cred_data.get("cred"),
                "userId": cred_data.get("userId"),
            }
        )

    async def _run_with_recovery(
        self,
        client: httpx.AsyncClient,
        device: str,
        credential: dict[str, str],
        enabled: list[str],
    ) -> tuple[list[GameResult], dict[str, str]]:
        """执行签到；森空岛返回鉴权失效（10000/10002）时自动恢复凭据并重试。

        若凭据续期/重签后仍报鉴权失效，最后再切换备用 UA 档案兜底重试，
        覆盖 User-Agent / 风控特征被拦截却被上游报成「请求异常」的情况。
        """

        ua = _UaState()
        reissued = False
        try:
            try:
                return await self._run(client, device, credential, enabled, ua), credential
            except _AuthExpired as exc:
                credential, reissued = await self._recover_credential(
                    client, device, credential, relogin=exc.relogin
                )
                ua.index = 0
            try:
                return await self._run(client, device, credential, enabled, ua), credential
            except _AuthExpired as exc:
                if reissued or not credential["oauthToken"]:
                    raise
                # signToken 续期后仍被拒（例如续期成功后变成 10002），说明 cred 本身
                # 也失效了：用 OAuth Token 重签一次，而不是直接放弃恢复流程。
                credential = await self._issue_credential(client, device, credential["oauthToken"])
                reissued = True
                ua.index = 0
                return await self._run(client, device, credential, enabled, ua), credential
        except _AuthExpired as exc:
            if len(SIGNED_PROFILES) <= 1:
                raise exc
            for index in range(1, len(SIGNED_PROFILES)):
                ua.index = index
                try:
                    logger.info(
                        "bettermas.signflow: 森空岛凭据恢复后仍报鉴权失效（%s），切换 UA 档案 %s 兜底重试",
                        exc,
                        SIGNED_PROFILES[index]["name"],
                    )
                    results = await self._run(client, device, credential, enabled, ua)
                    return results, credential
                except _AuthExpired:
                    continue
            raise exc

    async def _recover_credential(
        self,
        client: httpx.AsyncClient,
        device: str,
        credential: dict[str, str],
        *,
        relogin: bool,
    ) -> tuple[dict[str, str], bool]:
        """恢复凭据，返回 (新凭据, 是否已重新换取 cred)。"""

        if not relogin and credential["cred"] and credential["token"]:
            try:
                return await self._refresh(client, credential), False
            except _RateLimitError:
                # 续期限流是临时平台故障，不是凭据失效；继续上抛为可重试失败。
                raise
            except Exception:  # noqa: BLE001 - 续期失败时退回用 OAuth Token 重签
                logger.info("bettermas.signflow: 森空岛 signToken 续期失败，尝试重新换取 cred")
        if credential["oauthToken"]:
            return (
                await self._issue_credential(client, device, credential["oauthToken"]),
                True,
            )
        raise SignError("森空岛登录凭据已失效，请重新登录", code=ERR_AUTH, retryable=False)

    async def _refresh(
        self, client: httpx.AsyncClient, credential: dict[str, str]
    ) -> dict[str, str]:
        # 刷新 signToken 只需要 cred，不需要签名或 dId
        response, data = await _refresh_sign_token(
            client, credential["cred"], self._timeout, sleep=self._sleep
        )
        payload = data["data"]
        _update_server_clock(response, data)
        return parse_credential({**credential, "token": payload["token"]})

    async def _signed_get(
        self,
        client: httpx.AsyncClient,
        url: str,
        credential: dict[str, str],
        device: str,
        ua: _UaState | None = None,
    ) -> dict[str, Any]:
        return await _signed_request(
            client,
            "GET",
            url,
            credential,
            device,
            timeout=self._timeout,
            ua_state=ua,
            sleep=self._sleep,
        )

    async def _bindings(
        self,
        client: httpx.AsyncClient,
        credential: dict[str, str],
        device: str,
        app_code: str,
        ua: _UaState | None = None,
    ) -> list[dict[str, Any]]:
        payload = await self._signed_get(client, BINDING_URL, credential, device, ua)
        data = payload.get("data")
        if isinstance(data, list):
            groups = data
        elif isinstance(data, dict):
            groups = data.get("list")
            if groups is None and data.get("appCode"):
                groups = [data]
            elif groups is None and isinstance(data.get("bindingList"), list):
                groups = [{"appCode": app_code, "bindingList": data["bindingList"]}]
        else:
            groups = None
        if not isinstance(groups, list):
            raise ValueError("森空岛角色列表响应缺少绑定列表")
        result: list[dict[str, Any]] = []
        for group in groups:
            if not isinstance(group, dict):
                continue
            if (group.get("appCode") or group.get("app_code")) != app_code:
                continue
            items = group.get("bindingList")
            if items is None:
                items = group.get("binding_list")
            if isinstance(items, list):
                result.extend(item for item in items if isinstance(item, dict))
        return result

    async def _signed_post(
        self,
        client: httpx.AsyncClient,
        url: str,
        credential: dict[str, str],
        device: str,
        body: dict[str, Any] | None,
        extra_headers: dict[str, str] | None = None,
        ua: _UaState | None = None,
    ) -> dict[str, Any]:
        return await _signed_request(
            client,
            "POST",
            url,
            credential,
            device,
            body=body,
            extra_headers=extra_headers,
            allow_already=True,
            timeout=self._timeout,
            ua_state=ua,
            sleep=self._sleep,
        )

    async def _run(
        self,
        client: httpx.AsyncClient,
        device: str,
        credential: dict[str, str],
        enabled: list[str],
        ua: _UaState | None = None,
    ) -> list[GameResult]:
        results: list[GameResult] = []
        if "arknights" in enabled:
            results.extend(await self._sign_arknights(client, device, credential, ua))
        if "endfield" in enabled:
            results.extend(await self._sign_endfield(client, device, credential, ua))
        return results or [
            GameResult(
                key=PLATFORM,
                name=LABEL,
                status=RESULT_SKIPPED,
                reason="森空岛账号未绑定所选游戏角色",
            )
        ]

    async def _sign_arknights(
        self,
        client: httpx.AsyncClient,
        device: str,
        credential: dict[str, str],
        ua: _UaState | None = None,
    ) -> list[GameResult]:
        results: list[GameResult] = []
        try:
            characters = await self._bindings(client, credential, device, "arknights", ua)
        except _AuthExpired:
            raise
        except Exception as exc:  # noqa: BLE001
            return [
                GameResult(
                    key=f"{PLATFORM}:arknights",
                    name=GAMES["arknights"],
                    status=RESULT_FAILED,
                    reason=str(exc),
                )
            ]
        for index, character in enumerate(characters):
            uid = str(character.get("uid") or "").strip()
            game_id = character.get("gameId") or character.get("channelMasterId")
            nick = str(character.get("nickName") or character.get("channelName") or uid or "角色")
            key = f"{PLATFORM}:arknights:{uid or index}"
            if not uid or game_id in (None, ""):
                results.append(
                    GameResult(
                        key=key,
                        name=GAMES["arknights"],
                        status=RESULT_FAILED,
                        reason="森空岛角色绑定信息缺少 uid 或 gameId",
                    )
                )
                continue
            try:
                payload = await self._signed_post(
                    client,
                    ARKNIGHTS_SIGN_URL,
                    credential,
                    device,
                    {"gameId": game_id, "uid": uid},
                    ua=ua,
                )
                if is_already_signed(payload):
                    status, reward, reason = RESULT_ALREADY, "", ""
                elif str(payload.get("code")) in ("0", "200"):
                    status, reward, reason = RESULT_SUCCESS, _format_arknights_awards(payload.get("data")), ""
                else:
                    status = RESULT_FAILED
                    reward = ""
                    reason = str(payload.get("message") or "森空岛拒绝签到请求")
                results.append(
                    GameResult(key=key, name=f"{GAMES['arknights']}·{nick}", status=status, reward=reward, reason=reason)
                )
            except _AuthExpired:
                raise
            except Exception as exc:  # noqa: BLE001
                results.append(
                    GameResult(
                        key=key,
                        name=f"{GAMES['arknights']}·{nick}",
                        status=RESULT_FAILED,
                        reason=str(exc),
                    )
                )
            if index + 1 < len(characters):
                await self._sleep(0.5)
        return results

    async def _sign_endfield(
        self,
        client: httpx.AsyncClient,
        device: str,
        credential: dict[str, str],
        ua: _UaState | None = None,
    ) -> list[GameResult]:
        results: list[GameResult] = []
        try:
            characters = await self._bindings(client, credential, device, "endfield", ua)
        except _AuthExpired:
            raise
        except Exception as exc:  # noqa: BLE001
            return [
                GameResult(
                    key=f"{PLATFORM}:endfield",
                    name=GAMES["endfield"],
                    status=RESULT_FAILED,
                    reason=str(exc),
                )
            ]
        roles: list[tuple[dict[str, Any], dict[str, Any]]] = []
        for character in characters:
            for role in character.get("roles") or []:
                if isinstance(role, dict):
                    roles.append((character, role))
        for index, (character, role) in enumerate(roles):
            role_id = str(role.get("roleId") or "").strip()
            server_id = str(role.get("serverId") or "").strip()
            nick = str(role.get("nickname") or role.get("roleName") or role_id or "角色").strip()
            key = f"{PLATFORM}:endfield:{role_id or index}"
            if not role_id or not server_id:
                results.append(
                    GameResult(
                        key=key,
                        name=GAMES["endfield"],
                        status=RESULT_FAILED,
                        reason="终末地角色信息缺少 roleId 或 serverId",
                    )
                )
                continue
            try:
                payload = await self._signed_post(
                    client,
                    ENDFIELD_SIGN_URL,
                    credential,
                    device,
                    None,
                    extra_headers={
                        "Content-Type": "application/json",
                        "sk-game-role": f"3_{role_id}_{server_id}",
                        "referer": "https://game.skland.com/",
                        "origin": "https://game.skland.com/",
                    },
                    ua=ua,
                )
                if is_already_signed(payload):
                    status, reward, reason = RESULT_ALREADY, "", ""
                elif str(payload.get("code")) in ("0", "200"):
                    status, reward, reason = RESULT_SUCCESS, _format_endfield_awards(payload.get("data")), ""
                else:
                    status = RESULT_FAILED
                    reward = ""
                    reason = str(payload.get("message") or "森空岛拒绝签到请求")
                results.append(
                    GameResult(key=key, name=f"{GAMES['endfield']}·{nick}", status=status, reward=reward, reason=reason)
                )
            except _AuthExpired:
                raise
            except Exception as exc:  # noqa: BLE001
                results.append(
                    GameResult(
                        key=key,
                        name=f"{GAMES['endfield']}·{nick}",
                        status=RESULT_FAILED,
                        reason=str(exc),
                    )
                )
            if index + 1 < len(roles):
                await self._sleep(0.5)
        return results

    # ── 短信验证码登录（与扫码登录共用森空岛 OAuth 凭据结构） ──

    async def send_login_sms(
        self, phone: str, device: str, verification: dict[str, Any] | None = None
    ) -> str:
        phone_value = str(phone or "").strip()
        if not re.fullmatch(r"1[3-9]\d{9}", phone_value):
            raise ValueError("请输入有效的中国大陆手机号")
        body: dict[str, Any] = {"phone": phone_value, "type": 2}
        if isinstance(verification, dict):
            captcha = {
                key: str(verification.get(key) or "").strip()
                for key in ("geetest_challenge", "geetest_validate", "geetest_seccode")
            }
            if any(not value for value in captcha.values()):
                raise ValueError("森空岛人机验证结果不完整，请重新验证")
            body["captcha"] = captcha
        async with async_client(
            transport=self._transport, timeout=self._timeout, proxy=self._proxy
        ) as client:
            response = await _post_with_ua_fallback(
                client,
                PHONE_CODE_URL,
                json_body=body,
                header_variants=_hypergryph_header_variants(str(device or "")),
                sleep=self._sleep,
                allow_ua_fallback=False,
            )
        payload = _decode_json_object(response)
        data = payload.get("data")
        challenge = data.get("captcha") if isinstance(data, dict) else None
        if isinstance(challenge, dict) and challenge.get("gt") and challenge.get("challenge"):
            raise SmsCaptchaRequired(
                "森空岛发送验证码需要完成人机验证",
                {
                    "mode": "geetest3",
                    "gt": str(challenge.get("gt") or ""),
                    "challenge": str(challenge.get("challenge") or ""),
                    "newCaptcha": bool(challenge.get("new_captcha", True)),
                },
            )
        if str(payload.get("status")) not in ("0", "200"):
            raise ValueError(
                f"发送森空岛短信验证码失败：{payload.get('msg') or payload.get('message') or '上游拒绝请求'}"
            )
        return "验证码已发送"

    async def login_with_sms(self, phone: str, code: str, device: str) -> str:
        phone_value = str(phone or "").strip()
        code_value = str(code or "").strip()
        async with async_client(
            transport=self._transport, timeout=self._timeout, proxy=self._proxy
        ) as client:
            response = await _post_with_ua_fallback(
                client,
                PHONE_TOKEN_URL,
                json_body={"phone": phone_value, "code": code_value},
                header_variants=_hypergryph_header_variants(str(device or "")),
                sleep=self._sleep,
                allow_ua_fallback=False,
            )
            payload = _decode_json_object(response)
            data = payload.get("data")
            if str(payload.get("status")) not in ("0", "200") or not isinstance(data, dict):
                raise ValueError(
                    f"森空岛验证码登录失败：{payload.get('msg') or payload.get('message') or '验证码错误或已过期'}"
                )
            oauth_token = str(data.get("token") or "").strip()
            if not oauth_token:
                raise ValueError("森空岛验证码登录未返回账号凭据")
            device_id = await _device_id(client)
            grant = await _grant_code(client, oauth_token, device_id, sleep=self._sleep)
            cred_data = await _cred_by_code(client, grant, device_id, sleep=self._sleep)
        return serialize_credential(
            {
                "oauthToken": oauth_token,
                "token": cred_data.get("token"),
                "cred": cred_data.get("cred"),
                "userId": cred_data.get("userId"),
            }
        )

    # ── 扫码登录（供 /signflow/login/qr/* 使用） ──

    async def create_qr_login(self) -> dict[str, Any]:
        async with async_client(
            transport=self._transport, timeout=self._timeout, proxy=self._proxy
        ) as client:
            # 申请二维码不依赖数美设备验证；dId 只在最终换取凭据时使用。
            device = uuid.uuid4().hex
            response = await _post_with_ua_fallback(
                client,
                SCAN_CREATE_URL,
                json_body={},
                header_variants=_hypergryph_header_variants(),
                sleep=self._sleep,
            )
            payload = _json_object(response)
            data = payload.get("data")
            if not isinstance(data, dict) or not data.get("scanId") or not data.get("scanUrl"):
                raise ValueError("创建森空岛扫码登录失败：未返回有效二维码")
            return {
                "ticket": str(data["scanId"]),
                "qrUrl": str(data["scanUrl"]),
                "device": device,
            }

    async def query_qr_login(self, ticket: str, device: str = "") -> dict[str, Any]:
        del device
        async with async_client(
            transport=self._transport, timeout=self._timeout, proxy=self._proxy
        ) as client:
            response = await _get_with_ua_fallback(
                client, SCAN_STATUS_URL, params={"scanId": ticket}, sleep=self._sleep
            )
            if not response.is_success:
                raise ValueError(f"查询森空岛扫码状态失败：HTTP {response.status_code}")
            payload = _decode_json_object(response)
        raw_status = str(payload.get("status"))
        message = str(payload.get("msg") or payload.get("message") or "").strip()
        if raw_status == "0":
            data = payload.get("data")
            scan_code = str(data.get("scanCode") or "").strip() if isinstance(data, dict) else ""
            if not scan_code:
                raise ValueError("森空岛扫码已确认，但未返回 scanCode")
            return {"status": "Confirmed", "scanCode": scan_code, "message": ""}
        if "未扫码" in message:
            status = "Init"
        elif any(marker in message for marker in ("待确认", "已扫码")):
            status = "Scanned"
        elif any(marker in message for marker in ("失效", "过期")):
            status = "Expired"
        elif any(marker in message for marker in ("取消", "拒绝")):
            status = "Canceled"
        else:
            status = "Init"
        return {"status": status, "scanCode": "", "message": message}

    async def finalize_qr_login(self, scan_code: str) -> str:
        if not str(scan_code or "").strip():
            raise ValueError("森空岛扫码 scanCode 为空")
        async with async_client(
            transport=self._transport, timeout=self._timeout, proxy=self._proxy
        ) as client:
            device = await _device_id(client)
            response = await _post_with_ua_fallback(
                client,
                SCAN_TOKEN_URL,
                json_body={"scanCode": scan_code},
                header_variants=_hypergryph_header_variants(device),
                sleep=self._sleep,
            )
            payload = _json_object(response)
            data = payload.get("data")
            if not isinstance(data, dict) or not data.get("token"):
                raise ValueError("森空岛扫码响应未返回有效 Token")
            oauth_token = str(data["token"])
            grant = await _grant_code(client, oauth_token, device, sleep=self._sleep)
            cred_data = await _cred_by_code(client, grant, device, sleep=self._sleep)
            return serialize_credential(
                {
                    "oauthToken": oauth_token,
                    "token": cred_data.get("token"),
                    "cred": cred_data.get("cred"),
                    "userId": cred_data.get("userId"),
                }
            )


def _format_arknights_awards(payload: Any) -> str:
    if not isinstance(payload, dict):
        return ""
    awards = payload.get("awards")
    if not isinstance(awards, list):
        return ""
    parts: list[str] = []
    for award in awards:
        if not isinstance(award, dict):
            continue
        resource = award.get("resource")
        name = (
            str(resource.get("name") or "").strip()
            if isinstance(resource, dict)
            else str(resource or "").strip()
        )
        if not name:
            continue
        count = award.get("count")
        parts.append(f"{name}×{count if count not in (None, '') else 1}")
    return "、".join(parts)


def _format_endfield_awards(payload: Any) -> str:
    if not isinstance(payload, dict):
        return ""
    ids = payload.get("awardIds")
    resources = payload.get("resourceInfoMap")
    if not isinstance(ids, list) or not isinstance(resources, dict):
        return ""
    parts: list[str] = []
    for award in ids:
        if not isinstance(award, dict):
            continue
        key = award.get("id")
        if key in resources and isinstance(resources[key], dict) and resources[key].get("name"):
            count = resources[key].get("count", 1)
            parts.append(f"{resources[key]['name']}×{count if count not in (None, '') else 1}")
    return "、".join(parts)