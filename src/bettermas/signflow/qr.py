"""扫码登录会话管理：聚合各平台 Provider 的二维码创建 / 轮询 / 换取凭据。"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from dataclasses import dataclass, field
from typing import Any

from .providers import get_provider
from .providers.base import clear_providers, register_provider

logger = logging.getLogger("bettermas.signflow.qr")

QR_PLATFORMS = {"miyoushe": "米游社", "skland": "森空岛"}
QR_TIMEOUT_SECONDS = 180.0


@dataclass(slots=True)
class QrSession:
    login_id: str
    platform: str
    ticket: str
    device: str
    qr_url: str
    created_at: float
    status: str = "Init"
    message: str = ""
    result: dict[str, Any] | None = None
    locked: bool = False
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class QrLoginManager:
    """内存态扫码登录会话（进程内生命周期，重启后前端重新生成即可）。"""

    def __init__(self, *, timeout: float = QR_TIMEOUT_SECONDS) -> None:
        self._timeout = float(timeout)
        self._sessions: dict[str, QrSession] = {}

    def _cleanup(self) -> None:
        now = time.time()
        expired = [
            key
            for key, session in self._sessions.items()
            if now - session.created_at > self._timeout + 60
        ]
        for key in expired:
            self._sessions.pop(key, None)

    def _provider(self, platform: str):
        provider = get_provider(platform)
        if provider is None:
            raise ValueError(f"平台 {platform} 不支持扫码登录")
        if not hasattr(provider, "create_qr_login") or not hasattr(provider, "query_qr_login"):
            raise ValueError(f"平台 {platform} 暂未实现扫码登录")
        return provider

    async def start(self, platform: str) -> dict[str, Any]:
        platform = str(platform or "").strip().lower()
        if platform not in QR_PLATFORMS:
            raise ValueError("目前仅支持米游社 / 森空岛扫码登录")
        self._cleanup()
        provider = self._provider(platform)
        data = await provider.create_qr_login()
        ticket = str(data.get("ticket") or "").strip()
        qr_url = str(data.get("qrUrl") or data.get("qr_url") or "").strip()
        if not ticket or not qr_url:
            raise ValueError("平台未返回有效二维码")
        login_id = secrets.token_urlsafe(18)
        session = QrSession(
            login_id=login_id,
            platform=platform,
            ticket=ticket,
            device=str(data.get("device") or ""),
            qr_url=qr_url,
            created_at=time.time(),
        )
        self._sessions[login_id] = session
        return {
            "loginId": login_id,
            "platform": platform,
            "platformLabel": QR_PLATFORMS[platform],
            "qrUrl": qr_url,
            "expiresIn": int(self._timeout),
        }

    async def poll(self, login_id: str) -> dict[str, Any]:
        self._cleanup()
        session = self._sessions.get(str(login_id or "").strip())
        if session is None:
            return {"status": "Expired", "message": "扫码会话不存在或已过期，请重新生成二维码"}
        if time.time() - session.created_at > self._timeout and session.status not in (
            "Confirmed",
            "Expired",
        ):
            session.status = "Expired"
            session.message = "二维码已过期，请重新生成"
            return {"status": "Expired", "message": session.message}
        if session.result is not None:
            return {**session.result, "loginId": session.login_id, "platform": session.platform}
        async with session.lock:
            if session.result is not None:
                return {**session.result, "loginId": session.login_id, "platform": session.platform}
            provider = self._provider(session.platform)
            try:
                data = await provider.query_qr_login(session.ticket, session.device)
            except Exception as exc:  # noqa: BLE001 - 单次轮询失败不终止会话
                logger.warning("bettermas.signflow.qr: 轮询扫码状态失败：%s", exc)
                return {
                    "loginId": session.login_id,
                    "platform": session.platform,
                    "status": "Error",
                    "message": str(exc) or "查询扫码状态失败",
                }
            status = str(data.get("status") or "Init")
            if status == "Confirmed":
                token = data.get("token")
                token_field = data.get("tokenField") or data.get("token_field") or ""
                if not token and session.platform == "skland" and data.get("scanCode"):
                    token = await provider.finalize_qr_login(str(data["scanCode"]))
                    token_field = "SklandToken"
                if not token:
                    session.status = "Error"
                    session.message = "扫码确认成功但未取得可用凭据"
                    return {
                        "loginId": session.login_id,
                        "platform": session.platform,
                        **self._public(session),
                    }
                session.status = "Confirmed"
                session.result = {
                    "status": "Confirmed",
                    "platform": session.platform,
                    "platformLabel": QR_PLATFORMS[session.platform],
                    "tokenField": str(token_field),
                    "token": str(token),
                    "message": "扫码登录成功",
                }
                return {**session.result, "loginId": session.login_id}
            session.status = status
            session.message = str(data.get("message") or "")
            if status in ("Expired", "Canceled", "Error"):
                session.result = None
            return {
                "loginId": session.login_id,
                "platform": session.platform,
                "platformLabel": QR_PLATFORMS[session.platform],
                "status": session.status,
                "message": session.message,
            }

    @staticmethod
    def _public(session: QrSession) -> dict[str, Any]:
        return {"status": session.status, "message": session.message}

    def cancel(self, login_id: str) -> bool:
        return self._sessions.pop(str(login_id or "").strip(), None) is not None


__all__ = ["QrLoginManager", "QR_PLATFORMS", "clear_providers", "register_provider"]