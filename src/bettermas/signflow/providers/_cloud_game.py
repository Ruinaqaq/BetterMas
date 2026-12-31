"""米哈游云游戏签到 Provider 共用实现。

云原神、云·星穹铁道等米哈游云游戏共用「webLogin 换取 combo token →
查钱包免费时长 → 读取未读通知 → 确认通知 → 复查免费时长」的签到链路，
差异集中在业务域名、app_id、签名密钥与请求头，由子类通过类属性配置。
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import random
from typing import Any

import httpx

from ..accounts import AccountRecord
from ..state import (
    ERR_AUTH,
    ERR_CAPTCHA,
    ERR_NETWORK,
    ERR_PLATFORM,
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
    async_client,
    looks_like_ua_block,
    rate_limit_delay,
    swap_user_agent,
)
from .base import ProviderContext

logger = logging.getLogger("bettermas.signflow.providers.cloud_game")

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"
)
# 备用 UA 档案：与蛋挞启动器云游戏签到一致的 Chrome 99 UA，主 UA 被 WAF 拦截时切换重试。
CLOUD_FALLBACK_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/99.0.4844.84 Safari/537.36"
)
# 与蛋挞启动器云游戏签到一致：钱包入账可能比确认通知落后数秒，
# 未检测到新增时长且剩余免费时长较少时，等待 3–6 秒再复查一次钱包。
CLOUD_SETTLE_RECHECK_DELAY = (3.0, 6.0)
CLOUD_SETTLE_RECHECK_MAX_FREE_TIME = 600


def format_duration(minutes: int) -> str:
    """把云游戏钱包的免费时长（分钟）格式化为中文时长。"""

    hours, remaining = divmod(max(0, int(minutes)), 60)
    parts: list[str] = []
    if hours:
        parts.append(f"{hours} 小时")
    if remaining or not parts:
        parts.append(f"{remaining} 分钟")
    return " ".join(parts)


def parse_cookie(raw: str) -> dict[str, str]:
    cookies: dict[str, str] = {}
    for part in raw.replace("\n", ";").split(";"):
        if "=" not in part:
            continue
        key, value = part.split("=", 1)
        key = key.strip()
        if key:
            cookies[key] = value.strip()
    return cookies


def json_or_raise(response: httpx.Response, stage: str) -> dict[str, Any]:
    if response.status_code == 429:
        raise _RateLimitError(f"{stage}触发限流（HTTP 429），请稍后再试")
    if response.status_code >= 500:
        raise _ServerError(f"{stage}服务异常（HTTP {response.status_code}），请稍后再试")
    try:
        payload = response.json()
    except ValueError as exc:
        raise ValueError(f"{stage}返回非 JSON 响应，疑似被风控") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"{stage}返回数据格式无效")
    return payload


def build_combo_token(
    *,
    app_id: int | str,
    channel_id: int | str,
    combo_token: str,
    open_id: str,
    app_sign_key: bytes,
    game_biz: str,
) -> str:
    message = (
        f"app_id={app_id}&channel_id={channel_id}"
        f"&combo_token={combo_token}&open_id={open_id}"
    )
    signature = hmac.new(app_sign_key, message.encode("utf-8"), hashlib.sha256).hexdigest()
    return (
        f"ai={app_id};ci={channel_id};oi={open_id};ct={combo_token};"
        f"si={signature};bi={game_biz}"
    )


class _AuthError(ValueError):
    pass


class _BusinessError(ValueError):
    pass


class _RiskError(ValueError):
    pass


class _RateLimitError(ValueError):
    """HTTP 429 限流耗尽：属于可重试的平台失败，不等同于风控验证码。"""


class _ServerError(ValueError):
    """HTTP 5xx、空响应或非风控非 JSON 响应：属于可重试的瞬时故障。"""


def _wallet_gained(
    before: int,
    before_gain: int,
    after: int,
    after_gain: int,
) -> int:
    """计算本次实际新增的免费时长（分钟）。

    钱包可能首次查询就已返回 send_freetime（入账已完成），也可能在后续查询中
    才返回；同时 free_time 存在 600 分钟上限，send_freetime 可能大于实际入账，
    因此需要用余额增量与上限余量做约束，避免漏判首次入账或虚报溢出时长。
    """

    cap = CLOUD_SETTLE_RECHECK_MAX_FREE_TIME
    delta = max(0, after - before)
    later = max(0, after_gain)
    if later:
        later = min(later, max(0, cap - before))
    earlier = 0
    if before_gain > 0:
        base_before = max(0, before - before_gain)
        earlier = min(before_gain, max(0, cap - base_before))
    return max(delta, later, earlier)


class CloudGameProviderBase:
    """云游戏签到 Provider 共用基类。"""

    PLATFORM = ""
    LABEL = ""
    GAME_KEY = ""
    GAME_NAME = ""

    BASE_URL = ""
    WEB_LOGIN_URL = ""
    WALLET_URL = ""
    NOTIFICATIONS_URL = ""
    ACK_NOTIFICATION_URL = ""

    APP_ID = 0
    CHANNEL_ID = 1
    GAME_BIZ = ""
    APP_SIGN_KEY = b""
    AUTH_EXPIRED: frozenset[str] = frozenset({"-100", "10001"})
    RISK_CODES: frozenset[str] = frozenset()

    ORIGIN = ""
    REFERER = ""
    WEB_CLIENT_TYPE = "22"
    WEB_MDK_VERSION = "2.24.0"
    WEB_DEVICE_NAME = "Chrome"
    WEB_DEVICE_MODEL = "Chrome%20140.0.0.0"
    WEB_DEVICE_OS = "Windows%2010%2064-bit"
    DEFAULT_DEVICE_ID = "38d7fa104e5d7"
    USER_AGENT = DEFAULT_USER_AGENT
    WEB_EXTRA_HEADERS: dict[str, str] = {}
    TOKEN_FIELDS: tuple[str, ...] = ("MiyousheToken",)

    def __init__(
        self,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 30.0,
        proxy: str | None = None,
    ) -> None:
        self.name = self.PLATFORM
        self.label = self.LABEL
        self._transport = transport
        self._timeout = float(timeout)
        self._proxy = proxy

    @property
    def game_options(self) -> list[dict[str, str]]:
        return [{"id": self.GAME_KEY, "name": self.GAME_NAME, "key": f"{self.PLATFORM}:{self.GAME_KEY}"}]

    def _raw_credential(self, account: AccountRecord) -> str:
        for field in self.TOKEN_FIELDS:
            value = str(getattr(account, field, "") or "").strip()
            if value:
                return value
        return ""

    def build_targets(self, account: AccountRecord) -> list[Target]:
        if not self._raw_credential(account):
            return []
        return [
            Target(
                id=f"{account.uid}:{self.PLATFORM}",
                name=account.name or account.uid,
                provider=self.PLATFORM,
                account_uid=account.uid,
                account_name=account.name,
            )
        ]

    async def sign(self, ctx: ProviderContext) -> Outcome:
        raw = self._raw_credential(ctx.account)
        if not raw:
            raise SignError(
                f"未配置米游社凭据（{self.LABEL}复用米游社登录）",
                code=ERR_AUTH,
                retryable=False,
            )
        if not ctx.account.switch(f"{self.PLATFORM}:{self.GAME_KEY}", True):
            return Outcome(
                results=[
                    GameResult(
                        key=self.PLATFORM,
                        name=self.LABEL,
                        status=RESULT_SKIPPED,
                        reason=f"已关闭{self.LABEL}签到",
                    )
                ]
            )
        try:
            async with async_client(
                transport=self._transport, timeout=self._timeout, proxy=self._proxy
            ) as client:
                try:
                    credential, from_cookie = await self._prepare_credential(client, raw)
                except _BusinessError as exc:
                    # webLogin 的业务拒绝（如 retcode=-109）与官方 SignFlow 归类一致：
                    # 视为账号不可用云游戏而跳过，不当作登录失效，也不拖累普通签到。
                    return Outcome(
                        results=[
                            GameResult(
                                key=self.PLATFORM,
                                name=self.GAME_NAME,
                                status=RESULT_SKIPPED,
                                reason=f"{exc}，已跳过",
                            )
                        ]
                    )
                headers = self._api_headers(credential, raw)
                try:
                    before, before_gain = await self._query_wallet(client, headers)
                    ids = await self._list_notifications(client, headers)
                    for index, notification_id in enumerate(ids):
                        await self._ack(client, headers, notification_id)
                        if index + 1 < len(ids):
                            await self._sleep(1.0)
                    if ids:
                        await self._sleep(1.0)
                    after, send_gain = await self._query_wallet(client, headers)
                    gained = _wallet_gained(before, before_gain, after, send_gain)
                    if (
                        not gained
                        and before < CLOUD_SETTLE_RECHECK_MAX_FREE_TIME
                    ):
                        await self._sleep(random.uniform(*CLOUD_SETTLE_RECHECK_DELAY))
                        recheck, recheck_send_gain = await self._query_wallet(
                            client, headers
                        )
                        gained = _wallet_gained(
                            before, before_gain, recheck, recheck_send_gain
                        )
                except _BusinessError as exc:
                    if from_cookie:
                        return Outcome(
                            results=[
                                GameResult(
                                    key=self.PLATFORM,
                                    name=self.GAME_NAME,
                                    status=RESULT_SKIPPED,
                                    reason=f"{exc}，已跳过",
                                )
                            ]
                        )
                    raise SignError(str(exc), code=ERR_PLATFORM, retryable=True) from exc
                if gained:
                    return Outcome(
                        results=[
                            GameResult(
                                key=self.PLATFORM,
                                name=self.GAME_NAME,
                                status=RESULT_SUCCESS,
                                reward=f"新增 {format_duration(gained)}",
                            )
                        ]
                    )
                return Outcome(
                    results=[
                        GameResult(
                            key=self.PLATFORM,
                            name=self.GAME_NAME,
                            status=RESULT_SKIPPED,
                            reward="",
                            reason="今日未检测到新增免费时长（可能已领取或今日无需签到）",
                        )
                    ]
                )
        except SignError:
            raise
        except _RateLimitError as exc:
            raise SignError(str(exc), code=ERR_PLATFORM, retryable=True) from exc
        except _ServerError as exc:
            raise SignError(str(exc), code=ERR_PLATFORM, retryable=True) from exc
        except _RiskError as exc:
            raise SignError(str(exc), code=ERR_CAPTCHA, retryable=True) from exc
        except _AuthError as exc:
            raise SignError(str(exc), code=ERR_AUTH, retryable=False) from exc
        except httpx.HTTPError as exc:
            raise SignError(
                f"{self.LABEL}网络请求失败：{exc.__class__.__name__}", code=ERR_NETWORK
            ) from exc
        except Exception as exc:  # noqa: BLE001
            if isinstance(exc, ValueError):
                raise SignError(f"{self.LABEL}签到失败：{exc}", code=ERR_PLATFORM, retryable=True) from exc
            logger.exception("bettermas.signflow: %s签到内部异常", self.LABEL)
            raise SignError(
                f"{self.LABEL}签到内部异常：{exc.__class__.__name__}", code=ERR_PLATFORM
            ) from exc

    async def _sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)

    def _api_user_agents(self) -> tuple[str, ...]:
        primary = str(self.USER_AGENT or DEFAULT_USER_AGENT)
        if CLOUD_FALLBACK_USER_AGENT == primary:
            return (primary,)
        return (primary, CLOUD_FALLBACK_USER_AGENT)

    def _api_headers(self, credential: str, raw: str) -> dict[str, str]:
        return {
            "Accept": "*/*",
            "User-Agent": str(self.USER_AGENT or DEFAULT_USER_AGENT),
            "Referer": self.REFERER or "https://app.mihoyo.com",
            "x-rpc-combo_token": credential,
        }

    async def _prepare_credential(
        self, client: httpx.AsyncClient, raw: str
    ) -> tuple[str, bool]:
        value = raw.strip()
        if "ct=" in value and "oi=" in value and "bi=" in value:
            return value, False
        if not any(k in value for k in ("cookie_token", "stoken", "ltuid", "account_id")):
            raise ValueError(f"{self.LABEL}凭据格式无法识别，请填写 combo token 或米游社 Cookie")
        cookies = parse_cookie(value)
        cookie_token = cookies.get("cookie_token") or cookies.get("cookie_token_v2")
        if not cookie_token:
            raise ValueError(f"米游社 Cookie 缺少 cookie_token，请重新复制或改填{self.LABEL} combo token")
        device_id = cookies.get("_MHYUUID") or self.DEFAULT_DEVICE_ID
        device_fp = cookies.get("DEVICEFP") or device_id
        headers = {
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json",
            "Origin": self.ORIGIN,
            "Referer": self.REFERER,
            "User-Agent": self.USER_AGENT,
            "x-rpc-channel_id": str(self.CHANNEL_ID),
            "x-rpc-client_type": self.WEB_CLIENT_TYPE,
            "x-rpc-device_fp": device_fp,
            "x-rpc-device_id": device_id,
            "x-rpc-device_model": self.WEB_DEVICE_MODEL,
            "x-rpc-device_name": self.WEB_DEVICE_NAME,
            "x-rpc-device_os": self.WEB_DEVICE_OS,
            "x-rpc-game_biz": self.GAME_BIZ,
            "x-rpc-language": "zh-cn",
            "x-rpc-mdk_version": self.WEB_MDK_VERSION,
            "Cookie": "; ".join(f"{key}={value}" for key, value in cookies.items()),
        }
        if self.WEB_EXTRA_HEADERS:
            headers.update(self.WEB_EXTRA_HEADERS)
        response = None
        ua_candidates = self._api_user_agents()
        for index, user_agent in enumerate(ua_candidates):
            request_headers = {**headers, "User-Agent": user_agent}
            for attempt in range(RATE_LIMIT_MAX_RETRIES + 1):
                response = await client.post(
                    self.WEB_LOGIN_URL,
                    headers=request_headers,
                    json={"app_id": self.APP_ID, "channel_id": self.CHANNEL_ID},
                )
                if response.status_code != 429:
                    break
                if attempt >= RATE_LIMIT_MAX_RETRIES:
                    raise _RateLimitError(
                        f"{self.LABEL} Web 登录触发限流（HTTP 429），重试后仍未恢复，请稍后再试"
                    )
                wait = rate_limit_delay(response, attempt)
                if wait > RATE_LIMIT_MAX_WAIT:
                    raise _RateLimitError(
                        f"{self.LABEL} Web 登录触发限流（HTTP 429），冷却等待超过 30 秒，请稍后再试"
                    )
                await self._sleep(wait)
            if index + 1 < len(ua_candidates) and looks_like_ua_block(response):
                logger.info("bettermas.signflow: %s Web 登录疑似被 UA 拦截，切换备用 UA 重试", self.LABEL)
                continue
            break
        assert response is not None
        payload = json_or_raise(response, f"{self.LABEL} Web 登录")
        if str(payload.get("retcode")).strip() in self.AUTH_EXPIRED:
            raise _AuthError(f"米游社凭据已失效，无法登录{self.LABEL}")
        if str(payload.get("retcode")) not in ("0", "None"):
            raise _BusinessError(
                f"当前米游社账号无法使用{self.LABEL}（retcode={payload.get('retcode', '未知')}）"
            )
        data = payload.get("data")
        if not isinstance(data, dict) or not data.get("combo_token"):
            raise ValueError(f"{self.LABEL} Web 登录返回数据不完整")
        open_id = str(
            data.get("open_id")
            or cookies.get("ltuid_v2")
            or cookies.get("ltuid")
            or cookies.get("account_id")
            or ""
        )
        if not open_id:
            raise ValueError(f"{self.LABEL} Web 登录缺少 open_id")
        return (
            build_combo_token(
                app_id=data.get("app_id") or self.APP_ID,
                channel_id=data.get("channel_id") or self.CHANNEL_ID,
                combo_token=str(data["combo_token"]),
                open_id=open_id,
                app_sign_key=self.APP_SIGN_KEY,
                game_biz=self.GAME_BIZ,
            ),
            True,
        )

    @staticmethod
    def _quantity(value: Any) -> int:
        if isinstance(value, str) and value.strip().isdigit():
            value = int(value.strip())
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError("quantity 字段格式无效")
        return value

    async def _query_free_time(
        self, client: httpx.AsyncClient, headers: dict[str, str]
    ) -> int:
        free_time, _ = await self._query_wallet(client, headers)
        return free_time

    async def _query_wallet(
        self, client: httpx.AsyncClient, headers: dict[str, str]
    ) -> tuple[int, int]:
        """查询钱包，返回 (剩余免费时长, 本次入账时长 send_freetime)。"""

        payload = await self._request(client, "GET", self.WALLET_URL, headers)
        data = payload.get("data")
        free_time = data.get("free_time") if isinstance(data, dict) else None
        raw_free = free_time.get("free_time") if isinstance(free_time, dict) else None
        try:
            remaining = self._quantity(raw_free)
        except ValueError as exc:
            raise ValueError(f"{self.LABEL}钱包 free_time 字段格式无效") from exc
        raw_gain = free_time.get("send_freetime") if isinstance(free_time, dict) else None
        try:
            gained = 0 if raw_gain is None else self._quantity(raw_gain)
        except ValueError:
            gained = 0
        return remaining, gained

    async def _list_notifications(
        self, client: httpx.AsyncClient, headers: dict[str, str]
    ) -> list[Any]:
        payload = await self._request(client, "GET", self.NOTIFICATIONS_URL, headers)
        data = payload.get("data")
        items = data.get("list") if isinstance(data, dict) else None
        if not isinstance(items, list):
            return []
        return [
            item["id"]
            for item in items
            if isinstance(item, dict) and str(item.get("id") or "").strip()
        ]

    async def _ack(
        self, client: httpx.AsyncClient, headers: dict[str, str], notification_id: Any
    ) -> None:
        await self._request(
            client, "POST", self.ACK_NOTIFICATION_URL, headers, json_body={"id": notification_id}
        )

    async def _request(
        self,
        client: httpx.AsyncClient,
        method: str,
        url: str,
        headers: dict[str, str],
        *,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        ua_candidates = self._api_user_agents()
        for ua_index, user_agent in enumerate(ua_candidates):
            request_headers = swap_user_agent(headers, user_agent)
            for attempt in range(RATE_LIMIT_MAX_RETRIES + 1):
                response = await client.request(
                    method, url, headers=request_headers, json=json_body, timeout=self._timeout
                )
                if response.status_code != 429:
                    break
                if attempt >= RATE_LIMIT_MAX_RETRIES:
                    raise _RateLimitError(f"{self.LABEL}接口触发限流（HTTP 429），重试后仍未恢复，请稍后再试")
                wait = rate_limit_delay(response, attempt)
                if wait > RATE_LIMIT_MAX_WAIT:
                    raise _RateLimitError(f"{self.LABEL}接口触发限流（HTTP 429），冷却等待超过 30 秒，请稍后再试")
                await self._sleep(wait)
            if response.headers.get("x-rpc-aigis") not in (None, "", "{}"):
                raise _RiskError(f"{self.LABEL}接口触发人机验证，请稍后再试")
            if ua_index + 1 < len(ua_candidates) and looks_like_ua_block(response):
                logger.info(
                    "bettermas.signflow: %s 接口响应疑似被 UA 拦截（HTTP %s），切换备用 UA 重试",
                    self.LABEL,
                    response.status_code,
                )
                continue
            if response.status_code >= 500:
                raise _ServerError(
                    f"{self.LABEL}接口服务异常（HTTP {response.status_code}），请稍后再试"
                )
            text = response.text.strip()
            if not text:
                raise _ServerError(
                    f"{self.LABEL}接口返回空响应（HTTP {response.status_code}），请稍后再试"
                )
            try:
                payload = response.json()
            except ValueError as exc:
                lowered = text.lower()
                if any(
                    marker in lowered
                    for marker in (
                        "captcha",
                        "geetest",
                        "验证码",
                        "人机验证",
                        "风控",
                        "安全验证",
                        "challenge",
                    )
                ):
                    raise _RiskError(f"{self.LABEL}接口触发人机验证，请稍后再试") from exc
                raise _ServerError(
                    f"{self.LABEL}接口返回非 JSON 响应（HTTP {response.status_code}），请稍后再试"
                ) from exc
            if not isinstance(payload, dict):
                raise _ServerError(f"{self.LABEL}接口返回数据格式无效")
            retcode = str(payload.get("retcode")).strip()
            if retcode in self.AUTH_EXPIRED:
                raise _AuthError(f"{self.LABEL} combo token 已失效，请重新获取")
            if retcode in self.RISK_CODES:
                raise _RiskError(f"{self.LABEL}接口触发风控（错误码 {payload.get('retcode', '未知')}）")
            if retcode not in ("0", "None"):
                raise _BusinessError(f"{self.LABEL}接口失败（错误码 {payload.get('retcode', '未知')}）")
            return payload
        raise _RiskError(f"{self.LABEL}接口请求失败")


__all__ = [
    "CloudGameProviderBase",
    "build_combo_token",
    "format_duration",
    "json_or_raise",
    "parse_cookie",
]