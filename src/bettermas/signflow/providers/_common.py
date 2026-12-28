"""Provider 共用的小工具：代理解析与 httpx 客户端。"""

from __future__ import annotations

from contextlib import asynccontextmanager

import httpx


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