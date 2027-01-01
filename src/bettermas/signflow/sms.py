from __future__ import annotations

import logging
import re
import secrets
import time
import uuid
from dataclasses import dataclass, field
import inspect
from typing import Any, Callable

from .credentials import PendingTokenStore
from .providers import get_provider
from .providers._common import SmsCaptchaRequired

logger = logging.getLogger("bettermas.signflow.sms")

SMS_PLATFORMS = {
    "miyoushe": "米游社",
    "skland": "森空岛",
    "kuro": "库街区",
    "taygedo": "塔吉多",
}
TOKEN_FIELDS = {
    "miyoushe": "MiyousheToken",
    "skland": "SklandToken",
    "kuro": "KuroToken",
    "taygedo": "TaygedoToken",
}
SMS_TIMEOUT_SECONDS = 600.0
SMS_SEND_INTERVAL_SECONDS = 60.0
SMS_MAX_ATTEMPTS = 5
PHONE_PATTERN = r"^1[3-9]\d{9}$"

@dataclass(slots=True)
class SmsSession:
    login_id: str
    platform: str
    phone: str = field(repr=False)
    device: str = field(repr=False)
    uid: str = field(default="", repr=False)
    distinct: str = field(default="", repr=False)
    created_at: float = field(default_factory=time.time)
    sent: bool = False
    last_sent_at: float = 0.0
    attempts: int = 0
    meta: dict[str, Any] = field(default_factory=dict, repr=False)

class SmsLoginManager:

    def __init__(
        self,
        *,
        timeout: float = SMS_TIMEOUT_SECONDS,
        send_interval: float = SMS_SEND_INTERVAL_SECONDS,
        pending_store: PendingTokenStore | None = None,
        token_writer: Callable[[str, str, str], Any] | None = None,
        captcha_solver: Callable[[dict[str, Any]], Any] | None = None,
    ) -> None:
        self._timeout = float(timeout)
        self._send_interval = float(send_interval)
        self._pending = pending_store if pending_store is not None else PendingTokenStore()
        self._token_writer = token_writer
        self._captcha_solver = captcha_solver
        self._sessions: dict[str, SmsSession] = {}

    def _cleanup(self) -> None:
        now = time.time()
        expired = [
            key
            for key, session in self._sessions.items()
            if now - session.created_at > self._timeout
        ]
        for key in expired:
            self._sessions.pop(key, None)

    def _provider(self, platform: str):
        provider = get_provider(platform)
        if provider is None:
            raise ValueError(f"平台 {platform} 不支持验证码登录")
        if not hasattr(provider, "send_login_sms") or not hasattr(provider, "login_with_sms"):
            raise ValueError(f"平台 {platform} 暂未实现验证码登录")
        return provider

    def _session(self, login_id: str) -> SmsSession:
        self._cleanup()
        key = str(login_id or "").strip()
        session = self._sessions.get(key)
        if session is None:
            raise ValueError("验证码登录会话不存在或已过期，请重新获取验证码")
        return session

    def start(self, platform: str, phone: str, uid: str = "") -> dict[str, Any]:
        platform_value = str(platform or "").strip().lower()
        if platform_value not in SMS_PLATFORMS:
            raise ValueError("目前仅支持米游社 / 森空岛 / 库街区 / 塔吉多验证码登录")
        phone_value = str(phone or "").strip()
        if not re.fullmatch(PHONE_PATTERN, phone_value):
            raise ValueError("请输入有效的中国大陆手机号")
        self._cleanup()
        if len(self._sessions) >= 16:
            raise ValueError("登录会话过多，请关闭其他登录窗口或稍后重试")
        self._provider(platform_value)
        login_id = secrets.token_urlsafe(18)
        captcha_id = ""
        if platform_value == "kuro":
            from .providers.kuro import KURO_CAPTCHA_ID

            captcha_id = KURO_CAPTCHA_ID
        session = SmsSession(
            login_id=login_id,
            platform=platform_value,
            phone=phone_value,
            device=uuid.uuid4().hex,
            uid=str(uid or "").strip(),
            distinct=secrets.token_hex(16) if platform_value == "kuro" else "",
        )
        self._sessions[login_id] = session
        return {
            "loginId": login_id,
            "platform": platform_value,
            "platformLabel": SMS_PLATFORMS[platform_value],
            "needCaptcha": platform_value == "kuro",
            "captchaId": captcha_id,
            "captchaMode": "geetest4" if platform_value == "kuro" else "",
            "expiresIn": int(self._timeout),
        }

    async def _invoke_send(
        self, session: SmsSession, provider: Any, verification: Any
    ) -> Any:
        if session.platform == "kuro":
            if not isinstance(verification, dict):
                raise ValueError("请先完成人机验证")
            return await provider.send_login_sms(
                session.phone, verification, session.device, session.distinct
            )
        if session.platform == "taygedo":
            return await provider.send_login_sms(session.phone, session.device)
        return await provider.send_login_sms(
            session.phone, session.device, verification
        )

    async def _auto_solve(self, challenge: Any) -> tuple[Any, dict[str, Any]]:
        """尝试自动通过人机验证；返回 (重放用 verification 或 None, 给前端的状态信息)。"""

        info: dict[str, Any] = {"attempted": False, "solved": False, "message": ""}
        if self._captcha_solver is None:
            info["message"] = "服务端未接入自动人机验证"
            return None, info
        info["attempted"] = True
        try:
            solved = self._captcha_solver(challenge)
            if inspect.isawaitable(solved):
                solved = await solved
        except Exception as error:  # noqa: BLE001
            logger.warning(
                "bettermas.signflow.sms: 自动人机验证失败（%s: %s）",
                error.__class__.__name__,
                error,
            )
            info["message"] = str(error) or "自动人机验证失败，请手动完成验证"
            return None, info
        if not solved:
            info["message"] = "自动人机验证未开启或需人工完成验证"
            return None, info
        info["solved"] = True
        return solved, info

    async def send(self, login_id: str, verification: Any = None) -> dict[str, Any]:
        session = self._session(login_id)
        now = time.time()
        if session.sent and self._send_interval > 0:
            remaining = int(self._send_interval - (now - session.last_sent_at))
            if remaining > 0:
                raise ValueError(f"短信发送过于频繁，请 {remaining} 秒后重试")
        provider = self._provider(session.platform)
        auto_info: dict[str, Any] | None = None
        if (
            session.platform == "kuro"
            and not isinstance(verification, dict)
            and self._captcha_solver is not None
        ):
            from .providers.kuro import KURO_CAPTCHA_ID

            challenge = {
                "mode": "geetest4",
                "captchaId": KURO_CAPTCHA_ID,
                "gt": KURO_CAPTCHA_ID,
            }
            solved, auto_info = await self._auto_solve(challenge)
            if not solved:
                return self._need_captcha_payload(session, challenge, auto_info, "")
            verification = solved
        try:
            try:
                result = await self._invoke_send(session, provider, verification)
            except SmsCaptchaRequired as exc:
                challenge = exc.challenge
                solved, auto_info = await self._auto_solve(challenge)
                if not solved:
                    return self._need_captcha_payload(
                        session, challenge, auto_info, str(exc)
                    )
                logger.info(
                    "bettermas.signflow.sms: %s 自动人机验证已生成凭证，重试发送验证码",
                    session.platform,
                )
                try:
                    result = await self._invoke_send(session, provider, solved)
                except SmsCaptchaRequired as retry_exc:
                    auto_info["solved"] = False
                    auto_info["message"] = "自动人机验证未通过，请手动完成验证"
                    logger.info(
                        "bettermas.signflow.sms: %s 自动人机验证未通过，回退人工验证",
                        session.platform,
                    )
                    return self._need_captcha_payload(
                        session, retry_exc.challenge, auto_info, str(retry_exc)
                    )
        except SmsCaptchaRequired as exc:  # pragma: no cover - 防御性兜底
            return self._need_captcha_payload(
                session,
                exc.challenge,
                auto_info or {"attempted": False, "solved": False},
                str(exc),
            )
        message = "验证码已发送"
        if isinstance(result, dict):
            message = str(result.get("message") or message)
            for key, value in result.items():
                if key != "message" and value is not None:
                    session.meta[key] = value
        elif result:
            message = str(result)
        if login_id in self._sessions:
            session.sent = True
            session.last_sent_at = time.time()
            session.attempts = 0
        logger.info("bettermas.signflow.sms: %s 验证码已请求发送", session.platform)
        payload: dict[str, Any] = {
            "loginId": session.login_id,
            "platform": session.platform,
            "platformLabel": SMS_PLATFORMS[session.platform],
            "sent": True,
            "needCaptcha": False,
            "message": message,
        }
        if auto_info is not None and auto_info.get("attempted"):
            payload["autoCaptcha"] = auto_info
        return payload

    def _need_captcha_payload(
        self,
        session: SmsSession,
        challenge: Any,
        auto_info: dict[str, Any],
        fallback_message: str = "",
    ) -> dict[str, Any]:
        logger.info(
            "bettermas.signflow.sms: %s 发送验证码要求人机验证", session.platform
        )
        payload: dict[str, Any] = {
            "loginId": session.login_id,
            "platform": session.platform,
            "platformLabel": SMS_PLATFORMS[session.platform],
            "sent": False,
            "needCaptcha": True,
            "captcha": challenge,
            "message": fallback_message.strip() or "需要完成人机验证",
        }
        if auto_info:
            payload["autoCaptcha"] = auto_info
            if auto_info.get("attempted") and auto_info.get("message"):
                payload["message"] = f"自动验证未通过：{auto_info['message']}"
        return payload

    async def login(self, login_id: str, code: str) -> dict[str, Any]:
        session = self._session(login_id)
        if not session.sent:
            raise ValueError("请先获取短信验证码")
        code_value = str(code or "").strip()
        required_digits = 6 if session.platform == "kuro" else None
        if required_digits:
            if not re.fullmatch(r"\d{6}", code_value):
                raise ValueError("请输入六位短信验证码")
        elif not re.fullmatch(r"\d{4,8}", code_value):
            raise ValueError("请输入短信验证码")
        if session.attempts >= SMS_MAX_ATTEMPTS:
            raise ValueError("验证码尝试次数已用完，请重新发送")
        provider = self._provider(session.platform)
        session.attempts += 1
        if session.platform == "kuro":
            token = await provider.login_with_sms(
                session.phone, code_value, session.device, session.distinct
            )
        elif session.platform == "taygedo":
            token = await provider.login_with_sms(session.phone, code_value, session.device)
        elif session.platform == "skland":
            token = await provider.login_with_sms(session.phone, code_value, session.device)
        else:
            token = await provider.login_with_sms(
                session.phone,
                code_value,
                session.device,
                action_type=str(session.meta.get("actionType") or ""),
                aigis=str(session.meta.get("aigis") or ""),
            )
        token_field = TOKEN_FIELDS[session.platform]
        token_value = str(token)
        account_public: dict[str, Any] | None = None
        if self._token_writer is not None and session.uid:
            try:
                account_public = self._token_writer(
                    session.uid, token_field, token_value
                )
                if inspect.isawaitable(account_public):
                    account_public = await account_public
            except Exception:  # noqa: BLE001
                logger.exception(
                    "bettermas.signflow.sms: 账号 %s 直接写入登录凭据失败",
                    session.uid,
                )
        credential_id = ""
        if account_public is None:
            credential_id = self._pending.put(token_field, token_value)
        self._sessions.pop(login_id, None)
        logger.info("bettermas.signflow.sms: %s 验证码登录成功", session.platform)
        return {
            "status": "Confirmed",
            "platform": session.platform,
            "platformLabel": SMS_PLATFORMS[session.platform],
            "tokenField": token_field,
            "credentialId": credential_id,
            "account": account_public,
            "message": "登录成功",
        }

    def cancel(self, login_id: str) -> bool:
        return self._sessions.pop(str(login_id or "").strip(), None) is not None

__all__ = ["SmsLoginManager", "SMS_PLATFORMS", "TOKEN_FIELDS"]
