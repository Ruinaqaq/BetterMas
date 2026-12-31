"""Provider 共用的小工具：代理解析、限流重试与 httpx 客户端。"""

from __future__ import annotations

import random
from collections.abc import Mapping
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import httpx

# 限流语义（与蛋挞启动器米游社签到一致）：HTTP 429 是频率限制而非账号风控，
# 优先按 Retry-After 等待，否则 2/4 秒指数退避 + 0–0.5 秒抖动，最多重试 2 次；
# 单次冷却超过 30 秒则直接放弃，避免阻塞整个签到流程。
RATE_LIMIT_MAX_RETRIES = 2
RATE_LIMIT_MAX_WAIT = 30.0


def parse_retry_after(value: str | None) -> float | None:
    """解析 Retry-After（秒数或 HTTP 日期），解析失败返回 None。"""

    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        seconds = float(text)
    except ValueError:
        try:
            when = parsedate_to_datetime(text)
        except (TypeError, ValueError):
            return None
        if when is None:
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        seconds = (when - datetime.now(timezone.utc)).total_seconds()
    return max(0.0, seconds)


def rate_limit_delay(response: httpx.Response, attempt: int) -> float:
    """HTTP 429 重试等待：优先 Retry-After，否则 2/4 秒指数退避 + 0–0.5 秒抖动。"""

    retry_after = parse_retry_after(response.headers.get("Retry-After"))
    if retry_after is not None:
        return retry_after
    return float(2 << attempt) + random.uniform(0, 0.5)


def swap_user_agent(headers: Mapping[str, str], user_agent: str) -> dict[str, str]:
    """返回替换了 User-Agent 的新请求头（大小写不敏感去重，原字典不变）。"""

    updated = {key: value for key, value in headers.items() if key.lower() != "user-agent"}
    updated["User-Agent"] = user_agent
    return updated


def looks_like_ua_block(response: httpx.Response) -> bool:
    """响应是否疑似被 User-Agent / WAF 拦截。

    仅用于决定“换一套 UA 档案再试一次”，因此只认典型拦截特征：
    HTTP 429 明确是频率限制，不算 UA 拦截；HTTP 403 仅在返回非 JSON 页面时
    算拦截（空响应或 JSON 403 交给调用方按鉴权/业务错误处理）；5xx 与服务端
    异常一律视为可切换 UA 重试；2xx 返回空壳或非 JSON（通常是 HTML 验证页）也算拦截。
    """

    if response.status_code == 429:
        return False
    text = (response.text or "").strip()
    if response.status_code == 403:
        return bool(text) and not text.startswith("{")
    if response.status_code >= 500:
        return True
    if response.status_code >= 400:
        return False
    if not text:
        return True
    try:
        response.json()
    except ValueError:
        return True
    return False


class SmsCaptchaRequired(ValueError):
    """发送登录短信验证码时触发人机验证，需要前端完成验证后重试。"""

    def __init__(self, message: str, challenge: dict) -> None:
        super().__init__(message)
        self.challenge = dict(challenge)


def resolve_proxy(
    explicit: str | httpx.Proxy | None = None,
) -> str | httpx.Proxy | None:
    if explicit is not None:
        return explicit or None
    try:
        from auto_mas_core import Config  # type: ignore[import-not-found]

        value = getattr(Config, "proxy", None)
        if not value:
            return None
        # 宿主 Config.proxy 返回 httpx.Proxy 对象。它没有自定义 __str__，
        # str() 会得到 "Proxy('http://...')" 导致 httpx 解析失败；而且
        # httpx.Proxy 会把 userinfo 剥离到 .auth，转回字符串也会丢凭据。
        # httpx.AsyncClient 原生支持 Proxy 实例，直接原样透传。
        if isinstance(value, httpx.Proxy):
            return value
        return str(value).strip() or None
    except Exception:  # noqa: BLE001
        return None


@asynccontextmanager
async def async_client(
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = 30.0,
    proxy: str | httpx.Proxy | None = None,
):
    if transport is not None:
        async with httpx.AsyncClient(
            transport=transport, timeout=timeout, trust_env=False
        ) as client:
            yield client
        return
    async with httpx.AsyncClient(
        proxy=resolve_proxy(proxy), timeout=timeout, trust_env=False
    ) as client:
        yield client