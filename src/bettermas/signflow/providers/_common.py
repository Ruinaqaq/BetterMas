"""Provider 共用的小工具：代理解析与 httpx 客户端。"""

from __future__ import annotations

from contextlib import asynccontextmanager

import httpx


class SmsCaptchaRequired(ValueError):
    """发送登录短信验证码时触发人机验证，需要前端完成验证后重试。"""

    def __init__(self, message: str, challenge: dict) -> None:
        super().__init__(message)
        self.challenge = dict(challenge)


def resolve_proxy(explicit: str | None = None) -> str | None:
    if explicit is not None:
        return explicit or None
    try:
        from auto_mas_core import Config  # type: ignore[import-not-found]

        value = getattr(Config, "proxy", None)
        return str(value).strip() or None if value else None
    except Exception:  # noqa: BLE001
        return None


@asynccontextmanager
async def async_client(
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = 30.0,
    proxy: str | None = None,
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