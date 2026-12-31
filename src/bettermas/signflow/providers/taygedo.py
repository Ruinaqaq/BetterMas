"""塔吉多签到 Provider：应用内游戏日常任务 + 社区签到 + 可选云异环时长查询。

凭据支持纯 refreshToken 或 JSON（refreshToken / accessToken / uid / deviceId /
cloudToken / cloudUserId 等）。协议参考公开客户端行为独立实现（MIT）。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import re
import secrets
import string
import time
from typing import Any, Callable

import httpx
from Crypto.Cipher import AES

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
    async_client,
    looks_like_ua_block,
    rate_limit_delay,
    swap_user_agent,
)
from .base import ProviderContext

logger = logging.getLogger("bettermas.signflow.providers.taygedo")

PLATFORM = "taygedo"
LABEL = "塔吉多"
BASE_URL = "https://bbs-api.tajiduo.com"
REFRESH_URL = f"{BASE_URL}/usercenter/api/refreshToken"
GAME_ROLES_URL = f"{BASE_URL}/usercenter/api/v2/getGameRoles"
GAME_RECORD_CARDS_URL = f"{BASE_URL}/apihub/api/getGameRecordCard"
APP_SIGNIN_URL = f"{BASE_URL}/apihub/api/signin"
GAME_STATE_URL = f"{BASE_URL}/apihub/awapi/signin/state"
GAME_REWARDS_URL = f"{BASE_URL}/apihub/awapi/sign/rewards"
GAME_SIGN_URL = f"{BASE_URL}/apihub/awapi/sign"
USER_TASKS_URL = f"{BASE_URL}/apihub/api/getUserTasks"
RECOMMEND_POSTS_URL = f"{BASE_URL}/bbs/api/getRecommendPostList"
POST_FULL_URL = f"{BASE_URL}/bbs/api/getPostFull"
POST_LIKE_URL = f"{BASE_URL}/bbs/api/post/like"
POST_SHARE_URL = f"{BASE_URL}/bbs/api/post/share"
COIN_TASK_STATE_URL = f"{BASE_URL}/apihub/api/getUserCoinTaskState"
CLOUD_USER_INFO_URL = "https://user.laohu.com/cloud/game/getUserInfo"
LAOHU_SMS_SECRET = "89155cc4e8634ec5b1b6364013b23e3e"
LAOHU_SMS_APP_ID = "10550"
LAOHU_SMS_CHANNEL_ID = "1"
LAOHU_SMS_VERSION_CODE = "1"
LAOHU_SMS_SDK_VERSION = "4.129.0"
LAOHU_SMS_DEVICE_MODEL = "LGE-AN10"
LAOHU_SMS_DEVICE_SYS = "12"
LAOHU_SMS_TYPE = "16"
LAOHU_SMS_BID = "com.pwrd.htassistant"
SEND_SMS_CODE_URL = "https://user.laohu.com/m/newApi/sendPhoneCaptchaWithOutLogin"
CHECK_SMS_CODE_URL = "https://user.laohu.com/m/newApi/checkPhoneCaptchaWithOutLogin"
SMS_LOGIN_URL = "https://user.laohu.com/openApi/sms/new/login"
USER_CENTER_LOGIN_URL = f"{BASE_URL}/usercenter/api/login"
USER_CENTER_APP_ID = "10551"
DEFAULT_GAME_ID = "1289"
SMS_PHONE_PATTERN = r"^1[3-9]\d{9}$"

GAME_NAMES = {"1256": "幻塔", "1289": "异环", "cloud": "云异环"}
GAME_IDS = ("1256", "1289")
COMMUNITY_BY_GAME = {"1256": "1", "1289": "2"}
COMMUNITY_NAMES = {"1": "幻塔", "2": "异环"}
APP_VERSION = "1.1.0"
NATIVE_VERSION = "1.2.5"
APP_USER_AGENT = "okhttp/4.12.0"
APP_FALLBACK_USER_AGENT = "okhttp/3.14.9"
H5_USER_AGENT = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 Tajiduo/1.2.2"
)
H5_FALLBACK_USER_AGENT = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 16_6 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 Tajiduo/1.2.2"
)
# UA 风控兜底：主 UA 被 WAF/HTML 验证页拦截时，切到同客户端家族的备用 UA 重试一次。
UA_FALLBACKS: dict[str, str] = {
    APP_USER_AGENT: APP_FALLBACK_USER_AGENT,
    H5_USER_AGENT: H5_FALLBACK_USER_AGENT,
}


def _fallback_user_agent(headers: Any) -> str:
    if not isinstance(headers, dict):
        return ""
    for key, value in headers.items():
        if key.lower() == "user-agent":
            return UA_FALLBACKS.get(str(value).strip(), "")
    return ""


LOGIN_DS_SECRET = "pUds3dfMkl"

CLOUD_APP_ID = "10597"
CLOUD_APP_KEY = "f1b7f11fc3774f898e387368cce4da04"
CLOUD_CHANNEL_ID = "9"
CLOUD_BID = "com.pwrd.cloud.yh.laohu"
CLOUD_SDK_VERSION = "1.34.0"
CLOUD_APP_VERSION = "1.1.0"


def _make_ds() -> str:
    timestamp = str(int(time.time()))
    alphabet = string.ascii_letters + string.digits
    nonce = "".join(secrets.choice(alphabet) for _ in range(8))
    signature = hashlib.md5(
        f"{timestamp}{nonce}{NATIVE_VERSION}{LOGIN_DS_SECRET}".encode("utf-8")
    ).hexdigest()
    return f"{timestamp},{nonce},{signature}"


def _stable_device(seed: str) -> str:
    return hashlib.sha256(str(seed).encode("utf-8")).hexdigest().upper()[:32]


def _laohu_sms_sign(data: dict[str, Any]) -> str:
    values = "".join(str(data[key]) for key in sorted(data))
    return hashlib.md5(f"{values}{LAOHU_SMS_SECRET}".encode("utf-8")).hexdigest()


def _aes_base64_encode(value: str) -> str:
    key = LAOHU_SMS_SECRET[-16:].encode("utf-8")
    raw = str(value).encode("utf-8")
    pad = AES.block_size - (len(raw) % AES.block_size)
    encrypted = AES.new(key, AES.MODE_ECB).encrypt(raw + bytes([pad]) * pad)
    return base64.b64encode(encrypted).decode("ascii")


def _md5_join(data: dict[str, Any], secret: str) -> str:
    values = "".join(str(data[key]) for key in sorted(data))
    return hashlib.md5(f"{values}{secret}".encode("utf-8")).hexdigest()


def _resign_laohu_sms(data: dict[str, Any], *, time_ms: bool = False) -> dict[str, Any]:
    """重建老虎短信/登录接口的 t + sign（重试或切换 UA 前调用）。"""

    payload = {key: value for key, value in data.items() if key != "sign"}
    now = time.time() * 1000 if time_ms else time.time()
    payload["t"] = str(int(now))
    payload["sign"] = _laohu_sms_sign(payload)
    return payload


def _resign_cloud_params(params: dict[str, Any]) -> dict[str, Any]:
    """重建云异环时长接口的 t + sign（重试或切换 UA 前调用）。"""

    payload = {key: value for key, value in params.items() if key != "sign"}
    payload["t"] = str(int(time.time()))
    payload["sign"] = _md5_join(payload, CLOUD_APP_KEY)
    return payload


def _refresh_signed_kwargs(
    kwargs: dict[str, Any],
    resign: Callable[[dict[str, Any]], dict[str, Any]] | None,
) -> dict[str, Any]:
    """重试/切换 UA 前刷新带时间戳的请求头与表单/查询签名。"""

    updated = dict(kwargs)
    headers = updated.get("headers")
    if isinstance(headers, dict):
        headers = dict(headers)
        if headers.get("ds"):
            headers["ds"] = _make_ds()
        updated["headers"] = headers
    if resign is not None:
        if isinstance(updated.get("data"), dict):
            updated["data"] = resign(updated["data"])
        if isinstance(updated.get("params"), dict):
            updated["params"] = resign(updated["params"])
    return updated


def parse_credential(raw: str) -> dict[str, Any]:
    text = str(raw or "").strip()
    if not text:
        return {}
    if text.startswith("{"):
        try:
            value = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError("塔吉多凭据 JSON 格式无效") from exc
        if not isinstance(value, dict):
            raise ValueError("塔吉多凭据必须是 JSON 对象")
        credential = dict(value)
    else:
        credential = {"refreshToken": text}
    aliases = {
        "refresh_token": "refreshToken",
        "access_token": "accessToken",
        "device_id": "deviceId",
        "cloud_token": "cloudToken",
        "cloud_user_id": "cloudUserId",
        "cloud_device_id": "cloudDeviceId",
        "role_name": "roleName",
    }
    for source, target in aliases.items():
        if target not in credential and credential.get(source) is not None:
            credential[target] = credential[source]
    for key in (
        "refreshToken",
        "accessToken",
        "uid",
        "deviceId",
        "gameId",
        "cloudToken",
        "cloudUserId",
        "cloudDeviceId",
        "cloudRemainingDuration",
        "roleName",
    ):
        if credential.get(key) is not None:
            credential[key] = str(credential[key]).strip()
    return credential


def serialize_credential(credential: dict[str, Any]) -> str:
    persisted: dict[str, Any] = {}
    for key in (
        "refreshToken",
        "accessToken",
        "uid",
        "deviceId",
        "gameId",
        "roleName",
        "cloudToken",
        "cloudUserId",
        "cloudDeviceId",
        "cloudRemainingDuration",
    ):
        if credential.get(key) not in (None, ""):
            persisted[key] = str(credential[key])
    return json.dumps(persisted, ensure_ascii=False, separators=(",", ":"))


def _read_json(response: httpx.Response, stage: str) -> dict[str, Any]:
    # 塔吉多部分接口在 accessToken 过期时直接返回 HTTP 401/402/403 空响应（无 JSON），
    # 不能把它当成普通解析错误吞掉，否则上层会误判成“未绑定角色/无数据”。
    if response.status_code in (401, 402, 403):
        raise _AuthError(f"{stage}鉴权失败（HTTP {response.status_code}）")
    if response.status_code == 429:
        raise _RateLimitError(f"{stage}请求过于频繁（HTTP 429），重试后仍未恢复，请稍后再试")
    try:
        data = response.json()
    except ValueError as exc:
        text = (response.text or "")[:300].lower()
        if any(marker in text for marker in ("captcha", "risk", "安全验证", "风控")):
            raise _RiskError(f"{stage}触发风控或安全验证") from exc
        raise ValueError(f"{stage}返回非 JSON 响应（HTTP {response.status_code}）") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{stage}响应格式无效")
    return data


class _AuthError(ValueError):
    pass


class _RiskError(ValueError):
    pass


class _RateLimitError(ValueError):
    """接口限流耗尽：属于可重试的平台失败，不等同于风控或验证码。"""


class _ApiError(ValueError):
    pass


def _is_code(value: Any, expected: int) -> bool:
    return str(value).strip() == str(expected)


def _is_auth_reason(reason: str) -> bool:
    lowered = reason.lower()
    return any(marker in lowered for marker in ("401", "token", "登录", "鉴权", "失效", "未授权"))


def _api_error(stage: str, response: httpx.Response, data: dict[str, Any]) -> ValueError:
    raw_messages = [
        str(data.get("msg") or "").strip(),
        str(data.get("message") or "").strip(),
    ]
    message = next((item for item in raw_messages if item), "请求失败")
    combined = " ".join(item for item in raw_messages if item)
    code = str(data.get("code", "unknown")).strip()
    lowered = combined.lower()
    if any(marker in lowered for marker in ("风控", "安全验证", "captcha")):
        return _RiskError(f"{stage}触发风控：{message}")
    if code in ("429", "-429") or "频繁" in lowered or "rate limit" in lowered:
        return _RateLimitError(f"{stage}触发限流：{message}")
    # 上游部分接口把提示放在 message 字段（msg 为空或为默认文案），且云异环
    # 用的是“登陆失效”而非“登录失效”，这里合并两个字段一起判断，并覆盖 402 / 10004 过期码。
    if code in ("401", "4011", "402", "403", "10004", "22") or any(
        marker in combined for marker in ("登录", "登陆", "未登录", "失效")
    ):
        return _AuthError(f"{stage}鉴权失败（code={code}）：{message}")
    return _ApiError(f"{stage}失败（HTTP {response.status_code}，code={code}）：{message}")


def _native_headers(access_token: str, uid: str, device_id: str, *, app_version: str = NATIVE_VERSION) -> dict[str, str]:
    headers = {
        "accept": "application/json, text/plain, */*",
        "authorization": access_token,
        "uid": uid,
        "deviceid": device_id,
        "appversion": app_version,
        "platform": "android",
        "user-agent": APP_USER_AGENT,
    }
    if app_version == NATIVE_VERSION:
        headers["ds"] = _make_ds()
    return headers


def _h5_headers(access_token: str) -> dict[str, str]:
    return {
        "accept": "application/json",
        "authorization": access_token,
        "origin": "https://webstatic.tajiduo.com",
        "referer": "https://webstatic.tajiduo.com/",
        "user-agent": H5_USER_AGENT,
    }


class TaygedoProvider:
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

    async def _send(
        self,
        client: httpx.AsyncClient,
        method: str,
        url: str,
        *,
        allow_ua_fallback: bool = True,
        resign: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        **kwargs: Any,
    ) -> httpx.Response:
        """发送请求。

        - HTTP 429 视为限流而非风控，按 Retry-After / 指数退避重试；
        - 每次重试（含切换备用 UA 的首次请求）前重新生成 ds，以及调用方提供的
          body/query 时间戳签名（resign），避免退避后签名过期；
        - 响应疑似被 UA / WAF 拦截（403 HTML、5xx、2xx 非 JSON/空壳）时，
          切到备用 UA 再试一次，避免一次风控页直接判成鉴权失败；
          短信发送等非幂等接口可通过 ``allow_ua_fallback=False`` 禁用此重试。
        """

        headers = kwargs.get("headers")
        attempts: list[dict[str, Any]] = [kwargs]
        fallback_ua = _fallback_user_agent(headers) if allow_ua_fallback else ""
        if fallback_ua:
            attempts.append({**kwargs, "headers": swap_user_agent(headers, fallback_ua)})
        response: httpx.Response | None = None
        sent = False
        for index, attempt_kwargs in enumerate(attempts):
            for attempt in range(RATE_LIMIT_MAX_RETRIES + 1):
                request_kwargs = (
                    _refresh_signed_kwargs(attempt_kwargs, resign)
                    if sent
                    else attempt_kwargs
                )
                response = await client.request(method, url, **request_kwargs)
                sent = True
                if response.status_code != 429:
                    break
                if attempt >= RATE_LIMIT_MAX_RETRIES:
                    break
                wait = rate_limit_delay(response, attempt)
                if wait > RATE_LIMIT_MAX_WAIT:
                    break
                await self._sleep(wait)
            if index + 1 < len(attempts) and looks_like_ua_block(response):
                logger.info(
                    "bettermas.signflow: 塔吉多请求响应疑似被 UA 拦截（HTTP %s），切换备用 UA 重试",
                    response.status_code,
                )
                continue
            return response
        assert response is not None
        return response

    @property
    def game_options(self) -> list[dict[str, str]]:
        return [
            {"id": key, "name": name, "key": f"{PLATFORM}:{key}"}
            for key, name in GAME_NAMES.items()
        ]

    def build_targets(self, account: AccountRecord) -> list[Target]:
        if not str(account.TaygedoToken or "").strip():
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
        raw = str(ctx.account.TaygedoToken or "").strip()
        if not raw:
            raise SignError("未配置塔吉多凭据", code=ERR_AUTH, retryable=False)
        enabled = [key for key in GAME_NAMES if ctx.account.switch(f"{PLATFORM}:{key}", key != "cloud")]
        coin_enabled = bool(getattr(ctx, "taygedo_coin_enabled", False))
        if not enabled and not coin_enabled:
            return Outcome(
                results=[
                    GameResult(
                        key=PLATFORM,
                        name=LABEL,
                        status=RESULT_SKIPPED,
                        reason="已关闭塔吉多全部签到项",
                    )
                ]
            )
        try:
            credential = parse_credential(raw)
            original = serialize_credential(credential) if credential else raw
            if not credential:
                raise ValueError("塔吉多凭据为空")
            async with async_client(
                transport=self._transport, timeout=self._timeout, proxy=self._proxy
            ) as client:
                if not (credential.get("accessToken") and credential.get("uid")):
                    if credential.get("refreshToken"):
                        credential = await self._refresh(client, credential)
                    elif credential.get("cloudToken") and credential.get("cloudUserId"):
                        pass
                    else:
                        raise ValueError("塔吉多凭据缺少 refreshToken/accessToken 或云异环凭据")
                results: list[GameResult] = []
                access_token = str(credential.get("accessToken") or "").strip()
                uid = str(credential.get("uid") or "").strip()
                account_name = str(
                    credential.get("roleName") or uid or credential.get("cloudUserId") or "塔吉多"
                )
                roles: list[dict[str, str]] = []
                auth_error: Exception | None = None
                community_enabled = [k for k in ("1256", "1289") if k in enabled]
                if access_token and uid:
                    device_id = str(credential.get("deviceId") or "").strip() or _stable_device(
                        str(credential.get("refreshToken") or access_token or uid)
                    )
                    credential["deviceId"] = device_id
                    try:
                        roles, role_issues = await self._roles(client, access_token, uid, device_id)
                        if community_enabled:
                            by_game = {r["gameId"]: r for r in roles}
                            for game_id in community_enabled:
                                if game_id not in by_game:
                                    results.append(self._missing_role_result(game_id, role_issues))
                                    continue
                                community_id = COMMUNITY_BY_GAME[game_id]
                                results.append(
                                    await self._community_sign(
                                        client, access_token, uid, device_id, community_id
                                    )
                                )
                        for index, role in enumerate(roles):
                            if role["gameId"] not in enabled:
                                continue
                            results.append(
                                await self._game_task(client, access_token, role)
                            )
                            if index + 1 < len(roles):
                                await self._sleep(0.5)
                        if coin_enabled:
                            results.append(
                                await self._coin_tasks(client, access_token, uid, device_id)
                            )
                    except (_AuthError, _RiskError, _RateLimitError) as exc:
                        auth_error = exc
                if coin_enabled and not (access_token and uid) and auth_error is None:
                    results.append(
                        GameResult(
                            key=f"{PLATFORM}:coin",
                            name="塔塔币获取",
                            status=RESULT_SKIPPED,
                            reason="塔吉多凭据缺少 accessToken，无法执行塔塔币任务",
                            optional=True,
                        )
                    )
                if "cloud" in enabled and credential.get("cloudToken") and credential.get("cloudUserId"):
                    results.extend(await self._cloud(client, credential, account_name))
                if auth_error is not None:
                    if isinstance(auth_error, _RateLimitError):
                        raise SignError(str(auth_error), code=ERR_PLATFORM, retryable=True)
                    if isinstance(auth_error, _RiskError):
                        raise SignError(str(auth_error), code=ERR_CAPTCHA, retryable=True)
                    if credential.get("refreshToken"):
                        credential = await self._refresh(client, credential)
                        # 刷新后由下一次触发重试，本次返回明确失败结果
                        results.append(
                            GameResult(
                                key=f"{PLATFORM}:auth",
                                name=LABEL,
                                status=RESULT_FAILED,
                                reason="塔吉多访问凭据已过期，已刷新，请重新触发签到",
                            )
                        )
                    else:
                        raise SignError(str(auth_error), code=ERR_AUTH, retryable=False)
                if not results:
                    results.append(
                        GameResult(
                            key=PLATFORM,
                            name=LABEL,
                            status=RESULT_SKIPPED,
                            reason="塔吉多未绑定所选游戏角色",
                        )
                    )
                updated = serialize_credential(credential)
                if ctx.update_token and updated and updated != original:
                    ctx.update_token("TaygedoToken", updated)
                return Outcome(results=results)
        except SignError:
            raise
        except _AuthError as exc:
            raise SignError(str(exc), code=ERR_AUTH, retryable=False) from exc
        except _RateLimitError as exc:
            raise SignError(str(exc), code=ERR_PLATFORM, retryable=True) from exc
        except _RiskError as exc:
            raise SignError(str(exc), code=ERR_CAPTCHA, retryable=True) from exc
        except httpx.HTTPError as exc:
            raise SignError(f"塔吉多网络请求失败：{exc.__class__.__name__}", code=ERR_NETWORK) from exc
        except Exception as exc:  # noqa: BLE001
            if isinstance(exc, ValueError):
                raise SignError(f"塔吉多签到失败：{exc}", code=ERR_PLATFORM, retryable=True) from exc
            logger.exception("bettermas.signflow: 塔吉多签到内部异常")
            raise SignError(f"塔吉多签到内部异常：{exc.__class__.__name__}", code=ERR_PLATFORM) from exc

    async def _refresh(self, client: httpx.AsyncClient, credential: dict[str, Any]) -> dict[str, Any]:
        refresh_token = str(credential.get("refreshToken") or "").strip()
        if not refresh_token:
            raise _AuthError("塔吉多凭据缺少 refreshToken，请重新登录")
        device_id = str(credential.get("deviceId") or credential.get("cloudDeviceId") or "").strip()
        if not device_id:
            device_id = _stable_device(refresh_token)
        response = await self._send(client, "POST",
            REFRESH_URL,
            headers={
                "accept": "application/json, text/plain, */*",
                "authorization": refresh_token,
                "deviceId": device_id,
                "appVersion": NATIVE_VERSION,
                "platform": "android",
                "uid": str(credential.get("uid") or "0"),
                "debug-uid": "3",
                "ds": _make_ds(),
                "content-type": "application/x-www-form-urlencoded",
                "user-agent": APP_USER_AGENT,
            },
            timeout=self._timeout,
        )
        try:
            data = _read_json(response, "塔吉多刷新 Token")
        except ValueError:
            data = None
        code = data.get("code") if isinstance(data, dict) else None
        rejected = response.status_code in (401, 402, 403) or any(
            _is_code(code, v) for v in (22, 401, 402, 403, 4011)
        )
        if response.is_success and isinstance(data, dict) and _is_code(code, 0) and isinstance(data.get("data"), dict):
            refreshed = data["data"]
        elif rejected:
            raise _AuthError(f"塔吉多刷新 Token 被拒绝（HTTP {response.status_code}）")
        elif isinstance(data, dict):
            raise _api_error("塔吉多刷新 Token", response, data)
        else:
            raise ValueError(f"塔吉多刷新 Token 返回异常（HTTP {response.status_code}）")
        access_token = str(refreshed.get("accessToken") or "").strip()
        new_refresh = str(refreshed.get("refreshToken") or refreshed.get("refresh_token") or "").strip()
        if not access_token or not new_refresh:
            raise ValueError("塔吉多刷新接口未返回完整 accessToken / refreshToken")
        credential["accessToken"] = access_token
        credential["refreshToken"] = new_refresh
        if refreshed.get("uid") is not None:
            credential["uid"] = str(refreshed["uid"])
        credential.setdefault("deviceId", device_id)
        return credential

    # ── 短信验证码登录（塔吉多无扫码登录接口） ──

    @staticmethod
    def _sms_device(device: str) -> str:
        value = str(device or "").strip()
        return value or _stable_device(secrets.token_hex(16))

    def _sms_headers(self) -> dict[str, str]:
        return {
            "platform": "android",
            "Content-Type": "application/x-www-form-urlencoded",
            "user-agent": APP_USER_AGENT,
        }

    async def send_login_sms(self, phone: str, device: str) -> str:
        phone_value = str(phone or "").strip()
        if not re.fullmatch(SMS_PHONE_PATTERN, phone_value):
            raise ValueError("请输入有效的中国大陆手机号")
        device_id = self._sms_device(device)
        data: dict[str, Any] = {
            "deviceType": LAOHU_SMS_DEVICE_MODEL,
            "type": LAOHU_SMS_TYPE,
            "deviceId": device_id,
            "deviceName": LAOHU_SMS_DEVICE_MODEL,
            "versionCode": LAOHU_SMS_VERSION_CODE,
            "t": str(int(time.time())),
            "areaCodeId": "1",
            "appId": LAOHU_SMS_APP_ID,
            "deviceSys": LAOHU_SMS_DEVICE_SYS,
            "cellphone": phone_value,
            "deviceModel": LAOHU_SMS_DEVICE_MODEL,
            "sdkVersion": LAOHU_SMS_SDK_VERSION,
            "bid": LAOHU_SMS_BID,
            "channelId": LAOHU_SMS_CHANNEL_ID,
        }
        data["sign"] = _laohu_sms_sign(data)
        async with async_client(
            transport=self._transport, timeout=self._timeout, proxy=self._proxy
        ) as client:
            response = await self._send(client, "POST",
                SEND_SMS_CODE_URL,
                data=data,
                headers=self._sms_headers(),
                allow_ua_fallback=False,
                resign=_resign_laohu_sms,
            )
        payload = _read_json(response, "塔吉多发送短信验证码")
        message = str(payload.get("message") or payload.get("msg") or "").strip()
        if _is_code(payload.get("code"), 0) and response.is_success and (
            "发送成功" in message or not message
        ):
            return "验证码已发送"
        raise ValueError(self._safe_sms_message("发送短信验证码", payload))

    async def verify_login_sms(self, phone: str, code: str, device: str) -> None:
        phone_value = str(phone or "").strip()
        code_value = str(code or "").strip()
        if not re.fullmatch(SMS_PHONE_PATTERN, phone_value):
            raise ValueError("请输入有效的中国大陆手机号")
        if not re.fullmatch(r"\d{4,8}", code_value):
            raise ValueError("请输入短信验证码")
        device_id = self._sms_device(device)
        data: dict[str, Any] = {
            "deviceType": LAOHU_SMS_DEVICE_MODEL,
            "deviceId": device_id,
            "deviceName": LAOHU_SMS_DEVICE_MODEL,
            "versionCode": LAOHU_SMS_VERSION_CODE,
            "t": str(int(time.time())),
            "captcha": code_value,
            "appId": LAOHU_SMS_APP_ID,
            "deviceSys": LAOHU_SMS_DEVICE_SYS,
            "cellphone": phone_value,
            "deviceModel": LAOHU_SMS_DEVICE_MODEL,
            "sdkVersion": LAOHU_SMS_SDK_VERSION,
            "bid": LAOHU_SMS_BID,
            "channelId": LAOHU_SMS_CHANNEL_ID,
        }
        data["sign"] = _laohu_sms_sign(data)
        async with async_client(
            transport=self._transport, timeout=self._timeout, proxy=self._proxy
        ) as client:
            response = await self._send(client, "POST",
                CHECK_SMS_CODE_URL,
                data=data,
                headers=self._sms_headers(),
                allow_ua_fallback=False,
                resign=_resign_laohu_sms,
            )
        payload = _read_json(response, "塔吉多校验短信验证码")
        message = str(payload.get("message") or payload.get("msg") or "").strip()
        if _is_code(payload.get("code"), 0) and response.is_success and (
            "正确" in message or "成功" in message or not message
        ):
            return
        raise ValueError(self._safe_sms_message("校验验证码", payload))

    async def login_with_sms(self, phone: str, code: str, device: str) -> str:
        phone_value = str(phone or "").strip()
        code_value = str(code or "").strip()
        device_id = self._sms_device(device)
        await self.verify_login_sms(phone_value, code_value, device_id)
        data: dict[str, Any] = {
            "deviceType": LAOHU_SMS_DEVICE_MODEL,
            "idfa": "",
            "sign": "",
            "adm": "",
            "type": LAOHU_SMS_TYPE,
            "deviceId": device_id,
            "version": LAOHU_SMS_VERSION_CODE,
            "deviceName": LAOHU_SMS_DEVICE_MODEL,
            "mac": "",
            "t": str(int(time.time() * 1000)),
            "areaCodeId": "1",
            "captcha": _aes_base64_encode(code_value),
            "appId": LAOHU_SMS_APP_ID,
            "deviceSys": LAOHU_SMS_DEVICE_SYS,
            "cellphone": _aes_base64_encode(phone_value),
            "deviceModel": LAOHU_SMS_DEVICE_MODEL,
            "sdkVersion": LAOHU_SMS_SDK_VERSION,
            "bid": LAOHU_SMS_BID,
            "channelId": LAOHU_SMS_CHANNEL_ID,
        }
        data["sign"] = _laohu_sms_sign(data)
        async with async_client(
            transport=self._transport, timeout=self._timeout, proxy=self._proxy
        ) as client:
            response = await self._send(client, "POST",
                SMS_LOGIN_URL,
                data=data,
                headers=self._sms_headers(),
                allow_ua_fallback=False,
                resign=lambda payload: _resign_laohu_sms(payload, time_ms=True),
            )
            payload = _read_json(response, "塔吉多短信登录")
            result = payload.get("result")
            laohu_token = str(result.get("token") or "").strip() if isinstance(result, dict) else ""
            laohu_user_id = str(result.get("userId") or "").strip() if isinstance(result, dict) else ""
            if (
                not response.is_success
                or not _is_code(payload.get("code"), 0)
                or not laohu_token
                or not laohu_user_id
            ):
                message = str(payload.get("message") or payload.get("msg") or "").strip()
                if message and len(message) <= 80:
                    raise ValueError(f"塔吉多短信登录未完成：{message}")
                raise ValueError("塔吉多短信登录未返回完整凭据")
            user_center = await self._user_center_login(
                client, laohu_token, laohu_user_id, device_id
            )
        credential: dict[str, Any] = {
            "accessToken": user_center["accessToken"],
            "refreshToken": user_center["refreshToken"],
            "uid": user_center["uid"],
            "deviceId": device_id,
            "gameId": DEFAULT_GAME_ID,
            "cloudToken": laohu_token,
            "cloudUserId": laohu_user_id,
            "cloudDeviceId": device_id,
        }
        return serialize_credential(credential)

    async def _user_center_login(
        self,
        client: httpx.AsyncClient,
        laohu_token: str,
        laohu_user_id: str,
        device_id: str,
    ) -> dict[str, str]:
        form = {
            "token": laohu_token,
            "userIdentity": laohu_user_id,
            "appId": USER_CENTER_APP_ID,
        }

        async def _request(
            headers: dict[str, str],
        ) -> tuple[httpx.Response, dict[str, Any]]:
            response = await self._send(client, "POST",
                USER_CENTER_LOGIN_URL, headers=headers, data=form
            )
            payload = _read_json(response, "塔吉多用户中心登录")
            return response, payload

        def _message(payload: dict[str, Any]) -> str:
            return " ".join(
                item
                for item in (
                    str(payload.get("msg") or "").strip(),
                    str(payload.get("message") or "").strip(),
                )
                if item
            )

        # 当前客户端（1.2.5）协议：登录接口必须带 ds / appVersion / uid=0 /
        # debug-uid / deviceId（驼峰）。旧版 1.1.0 请求头会被上游直接返回
        # code=22 invalid request，导致短信验证码校验、老虎登录都成功却卡在
        # 用户中心换 Token 这一步（界面报“塔吉多用户中心登录未完成：invalid request”）。
        headers = {
            "accept": "application/json, text/plain, */*",
            "authorization": "",
            "appVersion": NATIVE_VERSION,
            "platform": "android",
            "uid": "0",
            "debug-uid": "3",
            "deviceId": device_id,
            "ds": _make_ds(),
            "content-type": "application/x-www-form-urlencoded",
            "user-agent": APP_USER_AGENT,
        }
        response, payload = await _request(headers)
        # 兼容兜底：上游偶发返回 code=1“系统错误”时，按旧版 1.1.0 头再试一次。
        # 注意旧版兜底头的 uid=10000000（而非 main 历史实现里的 10100300）并非笔误：
        # 与官方 SignFlow 协议兼容回退分支的请求头保持一致（appversion=1.1.0、uid=10000000、deviceid）。
        if (
            response.is_success
            and _is_code(payload.get("code"), 1)
            and "系统错误" in _message(payload)
        ):
            compat_headers = {
                "platform": "android",
                "Content-Type": "application/x-www-form-urlencoded",
                "deviceid": device_id,
                "authorization": "",
                "appversion": "1.1.0",
                "uid": "10000000",
                "User-Agent": APP_USER_AGENT,
            }
            try:
                compat_response, compat_payload = await _request(compat_headers)
            except Exception:
                compat_response, compat_payload = response, payload
            if compat_response.is_success and _is_code(compat_payload.get("code"), 0):
                response, payload = compat_response, compat_payload
        if not (
            response.is_success
            and _is_code(payload.get("code"), 0)
            and isinstance(payload.get("data"), dict)
        ):
            message = _message(payload)
            if message and len(message) <= 80:
                raise ValueError(f"塔吉多用户中心登录未完成：{message}")
            raise ValueError("塔吉多用户中心登录失败")
        data = payload["data"]
        access_token = str(data.get("accessToken") or "").strip()
        refresh_token = str(data.get("refreshToken") or "").strip()
        uid = str(data.get("uid") or "").strip()
        if not access_token or not refresh_token or not uid:
            raise ValueError("塔吉多用户中心登录未返回完整 Token")
        return {
            "accessToken": access_token,
            "refreshToken": refresh_token,
            "uid": uid,
        }

    @staticmethod
    def _safe_sms_message(stage: str, payload: dict[str, Any]) -> str:
        message = str(payload.get("message") or payload.get("msg") or "").strip()
        if message and len(message) <= 80 and "手机号" not in message:
            return f"塔吉多{stage}未完成：{message}"
        return f"塔吉多{stage}未完成，请检查验证码或稍后重试"

    @staticmethod
    def _missing_role_result(game_id: str, issues: list[str]) -> GameResult:
        name = f"{GAME_NAMES[game_id]}·角色"
        if issues:
            detail = "；".join(dict.fromkeys(issues))
            return GameResult(
                key=f"{PLATFORM}:{game_id}:role",
                name=name,
                status=RESULT_FAILED,
                reason=f"塔吉多角色信息获取失败：{detail}",
            )
        return GameResult(
            key=f"{PLATFORM}:{game_id}:role",
            name=name,
            status=RESULT_SKIPPED,
            reason="塔吉多未绑定该游戏角色",
        )

    async def _roles(
        self, client: httpx.AsyncClient, access_token: str, uid: str, device_id: str
    ) -> tuple[list[dict[str, str]], list[str]]:
        roles: list[dict[str, str]] = []
        issues: list[str] = []
        response: httpx.Response | None = None
        try:
            response = await self._send(client, "GET",
                GAME_RECORD_CARDS_URL,
                params={"uid": uid},
                headers=_native_headers(access_token, uid, device_id),
                timeout=self._timeout,
            )
            data = _read_json(response, "塔吉多游戏角色卡")
            if not _is_code(data.get("code"), 0):
                raise _api_error("塔吉多游戏角色卡", response, data)
            roles = _normalize_roles(_extract_roles(data.get("data")))
        except (_AuthError, _RiskError, _RateLimitError):
            raise
        except Exception as exc:  # noqa: BLE001
            issue = _role_issue("游戏角色卡", response, exc)
            issues.append(issue)
            logger.warning("bettermas.signflow: 塔吉多角色发现异常：%s", issue)
            roles = []
        if roles:
            return _dedupe(roles), issues
        for game_id in GAME_IDS:
            response = None
            try:
                response = await self._send(client, "GET",
                    GAME_ROLES_URL,
                    params={"gameId": game_id},
                    headers=_native_headers(access_token, uid, device_id, app_version=APP_VERSION),
                    timeout=self._timeout,
                )
                data = _read_json(response, f"塔吉多角色({game_id})")
                if not _is_code(data.get("code"), 0):
                    err = _api_error(f"塔吉多角色({game_id})", response, data)
                    if isinstance(err, (_AuthError, _RiskError, _RateLimitError)):
                        raise err
                    issue = _role_issue(f"角色查询({game_id})", response, err)
                    issues.append(issue)
                    logger.warning("bettermas.signflow: 塔吉多角色发现异常：%s", issue)
                    continue
                for item in _extract_roles(data.get("data")):
                    if not (
                        item.get("gameId")
                        or item.get("game_id")
                        or item.get("gameID")
                    ):
                        item = {**item, "gameId": game_id}
                    normalized = _normalize_roles([item])
                    roles.extend(normalized)
            except (_AuthError, _RiskError, _RateLimitError):
                raise
            except Exception as exc:  # noqa: BLE001
                issue = _role_issue(f"角色查询({game_id})", response, exc)
                issues.append(issue)
                logger.warning("bettermas.signflow: 塔吉多角色发现异常：%s", issue)
                continue
        return _dedupe(roles), issues

    async def _community_sign(
        self,
        client: httpx.AsyncClient,
        access_token: str,
        uid: str,
        device_id: str,
        community_id: str,
    ) -> GameResult:
        name = COMMUNITY_NAMES.get(community_id, community_id)
        key = f"{PLATFORM}:community:{community_id}"
        try:
            response = await self._send(client, "POST",
                APP_SIGNIN_URL,
                headers={
                    **_native_headers(access_token, uid, device_id),
                    "content-type": "application/x-www-form-urlencoded",
                },
                data={"communityId": community_id},
                timeout=self._timeout,
            )
            data = _read_json(response, f"{name}社区签到")
            message = str(data.get("msg") or data.get("message") or "").strip()
            reward = _format_community_reward(data.get("data"))
            if _is_code(data.get("code"), 0):
                return GameResult(
                    key=key, name=f"{name}社区签到", status=RESULT_SUCCESS, reward=reward
                )
            if _is_already_signed(message):
                return GameResult(
                    key=key, name=f"{name}社区签到", status=RESULT_ALREADY, reward=reward
                )
            if response.status_code in (401, 403):
                raise _AuthError(message or "塔吉多社区签到鉴权失败")
            return GameResult(
                key=key,
                name=f"{name}社区签到",
                status=RESULT_FAILED,
                reason=message or f"HTTP {response.status_code}",
                optional=True,
            )
        except (_AuthError, _RiskError, _RateLimitError):
            raise
        except Exception as exc:  # noqa: BLE001
            return GameResult(
                key=key,
                name=f"{name}社区签到",
                status=RESULT_FAILED,
                reason=str(exc),
                optional=True,
            )

    # ── 塔塔币（金币）每日任务：签到 / 浏览 / 点赞 / 分享 ──────────────────────

    async def _coin_tasks(
        self, client: httpx.AsyncClient, access_token: str, uid: str, device_id: str
    ) -> GameResult:
        key = f"{PLATFORM}:coin"
        name = "塔塔币获取"
        headers = _native_headers(access_token, uid, device_id)
        try:
            targets = await self._coin_task_remaining(client, headers)
            had_pending = any(targets.values())
            done = {"browse": 0, "like": 0, "share": 0}
            errors: list[str] = []
            if targets.get("signin", 0) > 0:
                await self._bbs_coin_signin(client, access_token, uid, device_id)
            posts: list[dict[str, Any]] = []
            if any(targets.get(kind, 0) > 0 for kind in ("browse", "like", "share")):
                posts = await self._recommend_posts(client, access_token, uid, device_id)
            browsed: list[dict[str, Any]] = []
            seen_post_ids: set[str] = set()
            for post in posts:
                post_id = str(post.get("postId") or "").strip()
                if not post_id or post_id in seen_post_ids:
                    continue
                if done["browse"] >= targets.get("browse", 0):
                    break
                seen_post_ids.add(post_id)
                await self._sleep(0.8)
                try:
                    detail = await self._post_full(client, headers, post_id)
                    browsed.append({**post, **detail, "postId": post_id})
                    done["browse"] += 1
                except (_AuthError, _RiskError, _RateLimitError):
                    raise
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"浏览帖子失败：{exc}")
                    break
            liked_ids: set[str] = set()
            for post in [*browsed, *posts]:
                if done["like"] >= targets.get("like", 0):
                    break
                post_id = str(post.get("postId") or "").strip()
                if not post_id or post_id in liked_ids:
                    continue
                liked_ids.add(post_id)
                if post.get("liked"):
                    continue
                await self._sleep(0.6)
                try:
                    await self._like_post(client, headers, post_id)
                    done["like"] += 1
                except (_AuthError, _RiskError, _RateLimitError):
                    raise
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"点赞帖子失败：{exc}")
            if done["share"] < targets.get("share", 0):
                share_post = next(
                    (
                        item
                        for item in [*browsed, *posts]
                        if str(item.get("postId") or "").strip()
                    ),
                    None,
                )
                if share_post is None:
                    errors.append("没有可分享的帖子")
                else:
                    await self._sleep(0.6)
                    try:
                        await self._share_post(
                            client, headers, str(share_post["postId"])
                        )
                        done["share"] += 1
                    except (_AuthError, _RiskError, _RateLimitError):
                        raise
                    except Exception as exc:  # noqa: BLE001
                        errors.append(f"分享帖子失败：{exc}")
            for kind, label in (("browse", "浏览"), ("like", "点赞"), ("share", "分享")):
                need = targets.get(kind, 0)
                if done[kind] < need and not any(label in item for item in errors):
                    errors.append(f"{label}任务未完成（{done[kind]}/{need}）")
            coin_text = await self._coin_state_text(client, access_token)
            if errors:
                return GameResult(
                    key=key,
                    name=name,
                    status=RESULT_FAILED,
                    reason="；".join(errors),
                    reward=coin_text,
                    optional=True,
                )
            status = RESULT_SUCCESS if had_pending else RESULT_ALREADY
            return GameResult(
                key=key,
                name=name,
                status=status,
                reason="今日塔塔币任务已完成" if status == RESULT_ALREADY else "",
                reward=coin_text,
                optional=True,
            )
        except _AuthError:
            raise
        except _RateLimitError as exc:
            return GameResult(
                key=key,
                name=name,
                status=RESULT_FAILED,
                reason=str(exc),
                optional=True,
            )
        except _RiskError as exc:
            return GameResult(
                key=key,
                name=name,
                status=RESULT_RISK,
                reason=str(exc),
                optional=True,
            )
        except Exception as exc:  # noqa: BLE001
            return GameResult(
                key=key,
                name=name,
                status=RESULT_FAILED,
                reason=str(exc),
                optional=True,
            )

    async def _coin_task_remaining(
        self, client: httpx.AsyncClient, headers: dict[str, str]
    ) -> dict[str, int]:
        response = await self._send(client, "GET",
            USER_TASKS_URL,
            params={"gid": "1"},
            headers=headers,
            timeout=self._timeout,
        )
        data = _read_json(response, "塔吉多金币任务")
        if not _is_code(data.get("code"), 0):
            raise _api_error("塔吉多金币任务", response, data)
        payload = data.get("data")
        tasks = payload.get("task_list1") if isinstance(payload, dict) else None
        if not isinstance(tasks, list):
            raise ValueError("塔吉多金币任务列表格式无效")
        code_map = {
            "signin_c": "signin",
            "browse_post_c": "browse",
            "like_post_c": "like",
            "share": "share",
        }
        remaining: dict[str, int] = {}
        for item in tasks:
            if not isinstance(item, dict):
                continue
            code = str(item.get("code") or item.get("taskKey") or "").strip()
            kind = code_map.get(code)
            if not kind:
                continue
            limit = _to_optional_int(item.get("limitTimes"))
            complete = _to_optional_int(item.get("completeTimes")) or 0
            if limit is None:
                limit = 1 if kind in ("signin", "share") else 5
            remaining[kind] = max(0, limit - complete)
        if not remaining:
            raise ValueError("未识别到塔吉多金币任务")
        for kind in ("signin", "browse", "like", "share"):
            remaining.setdefault(kind, 0)
        return remaining

    async def _bbs_coin_signin(
        self, client: httpx.AsyncClient, access_token: str, uid: str, device_id: str
    ) -> None:
        response = await self._send(client, "POST",
            APP_SIGNIN_URL,
            headers={
                **_native_headers(access_token, uid, device_id),
                "content-type": "application/x-www-form-urlencoded",
            },
            data={"communityId": "2"},
            timeout=self._timeout,
        )
        data = _read_json(response, "塔吉多社区签到")
        if _is_code(data.get("code"), 0):
            return
        message = str(data.get("msg") or data.get("message") or "").strip()
        if _is_already_signed(message):
            return
        raise _api_error("塔吉多社区签到", response, data)

    async def _recommend_posts(
        self, client: httpx.AsyncClient, access_token: str, uid: str, device_id: str
    ) -> list[dict[str, Any]]:
        headers = _native_headers(access_token, uid, device_id)
        response = await self._send(client, "GET",
            RECOMMEND_POSTS_URL,
            params={"communityId": "2", "count": "20", "page": "1"},
            headers=headers,
            timeout=self._timeout,
        )
        data = _read_json(response, "塔吉多推荐帖子")
        if not _is_code(data.get("code"), 0):
            raise _api_error("塔吉多推荐帖子", response, data)
        payload = data.get("data")
        items: list[Any] = []
        if isinstance(payload, list):
            items = payload
        elif isinstance(payload, dict):
            for field in ("list", "posts", "postList", "items"):
                value = payload.get(field)
                if isinstance(value, list):
                    items = value
                    break
        posts: list[dict[str, Any]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            post_id = item.get("postId") or item.get("id") or item.get("post_id")
            if not post_id:
                continue
            self_op = (
                item.get("selfOperation")
                if isinstance(item.get("selfOperation"), dict)
                else {}
            )
            liked = bool(
                self_op.get("liked") or item.get("liked") or item.get("isLike")
            )
            posts.append({"postId": str(post_id), "liked": liked})
        if not posts:
            raise ValueError("塔吉多未返回可浏览的帖子")
        return posts

    async def _post_full(
        self, client: httpx.AsyncClient, headers: dict[str, str], post_id: str
    ) -> dict[str, Any]:
        response = await self._send(client, "GET",
            POST_FULL_URL,
            params={"postId": post_id},
            headers=headers,
            timeout=self._timeout,
        )
        data = _read_json(response, "塔吉多浏览帖子")
        if not _is_code(data.get("code"), 0):
            message = str(data.get("msg") or data.get("message") or "").strip()
            if _is_code(data.get("code"), 522) or _is_already_signed(message):
                return {}
            raise _api_error("塔吉多浏览帖子", response, data)
        payload = data.get("data")
        post = (
            payload.get("post")
            if isinstance(payload, dict) and isinstance(payload.get("post"), dict)
            else payload
        )
        liked = False
        if isinstance(post, dict):
            self_op = (
                post.get("selfOperation")
                if isinstance(post.get("selfOperation"), dict)
                else {}
            )
            liked = bool(self_op.get("liked"))
        return {"liked": liked}

    async def _like_post(
        self, client: httpx.AsyncClient, headers: dict[str, str], post_id: str
    ) -> None:
        response = await self._send(client, "POST",
            POST_LIKE_URL,
            headers={
                **headers,
                "content-type": "application/x-www-form-urlencoded",
            },
            data={"postId": post_id},
            timeout=self._timeout,
        )
        data = _read_json(response, "塔吉多点赞帖子")
        if _is_code(data.get("code"), 0):
            return
        message = str(data.get("msg") or data.get("message") or "").strip()
        if _is_code(data.get("code"), 522) or _is_already_signed(message):
            return
        raise _api_error("塔吉多点赞帖子", response, data)

    async def _share_post(
        self, client: httpx.AsyncClient, headers: dict[str, str], post_id: str
    ) -> None:
        response = await self._send(client, "POST",
            POST_SHARE_URL,
            headers={
                **headers,
                "content-type": "application/x-www-form-urlencoded",
            },
            data={"platform": "qq", "postId": post_id},
            timeout=self._timeout,
        )
        data = _read_json(response, "塔吉多分享帖子")
        if _is_code(data.get("code"), 0):
            return
        message = str(data.get("msg") or data.get("message") or "").strip()
        if _is_code(data.get("code"), 522) or _is_already_signed(message):
            return
        raise _api_error("塔吉多分享帖子", response, data)

    async def _coin_state_text(
        self, client: httpx.AsyncClient, access_token: str
    ) -> str:
        try:
            response = await self._send(client, "GET",
                COIN_TASK_STATE_URL,
                headers=_h5_headers(access_token),
                timeout=self._timeout,
            )
            data = _read_json(response, "塔吉多塔塔币状态")
            if not _is_code(data.get("code"), 0):
                err = _api_error("塔吉多塔塔币状态", response, data)
                if isinstance(err, (_AuthError, _RiskError, _RateLimitError)):
                    raise err
                return ""
            if not isinstance(data.get("data"), dict):
                return ""
            state = data["data"]
            today = _to_optional_int(state.get("todayCoin"))
            limit = _to_optional_int(state.get("limitCoin"))
            if today is not None and limit is not None:
                return f"今日塔塔币 {today}/{limit}"
            if today is not None:
                return f"今日塔塔币 {today}"
            for field in ("goldCoin", "goldNum", "totalCoin"):
                gold = _to_optional_int(state.get(field))
                if gold is not None:
                    return f"塔塔币 {gold}"
        except (_AuthError, _RiskError, _RateLimitError):
            raise
        except Exception:  # noqa: BLE001
            return ""
        return ""

    async def _game_task(
        self, client: httpx.AsyncClient, access_token: str, role: dict[str, str]
    ) -> GameResult:
        game_id = role["gameId"]
        role_id = role["roleId"]
        role_name = role.get("roleName") or role_id
        game_name = GAME_NAMES.get(game_id, game_id)
        key = f"{PLATFORM}:{game_id}:{role_id}"
        display = f"{game_name}·{role_name}"
        headers = _h5_headers(access_token)
        try:
            state_resp = await self._send(client, "GET",
                GAME_STATE_URL, params={"gameId": game_id}, headers=headers, timeout=self._timeout
            )
            state_data = _read_json(state_resp, f"{display}签到状态")
            if not _is_code(state_data.get("code"), 0) or not isinstance(state_data.get("data"), dict):
                raise _api_error(f"{display}签到状态", state_resp, state_data)
            state = state_data["data"]
            days = _to_optional_int(state.get("days"))
            reward_map: dict[str, Any] = {}
            try:
                rewards_resp = await self._send(client, "GET",
                    GAME_REWARDS_URL, params={"gameId": game_id}, headers=headers, timeout=self._timeout
                )
                rewards_data = _read_json(rewards_resp, f"{display}签到奖励")
                payload = rewards_data.get("data")
                if isinstance(payload, list):
                    reward_map = {"items": payload}
                elif isinstance(payload, dict):
                    reward_map = payload
            except Exception:
                reward_map = {}
            if _game_state_signed(state):
                status = RESULT_ALREADY
                day_index = (days - 1) if days is not None else 0
            else:
                response = await self._send(client, "POST",
                    GAME_SIGN_URL,
                    headers={**headers, "content-type": "application/x-www-form-urlencoded"},
                    data={"gameId": game_id, "roleId": role_id},
                    timeout=self._timeout,
                )
                data = _read_json(response, f"{display}日常任务")
                message = str(data.get("msg") or data.get("message") or "").strip()
                if _is_code(data.get("code"), 0):
                    status = RESULT_SUCCESS
                elif str(data.get("code")) == "5052" or _is_already_signed(message):
                    status = RESULT_ALREADY
                else:
                    err = _api_error(f"{display}日常任务", response, data)
                    if isinstance(err, _AuthError):
                        raise err
                    return GameResult(key=key, name=display, status=RESULT_FAILED, reason=str(err))
                day_index = days if days is not None else 0
            return GameResult(
                key=key,
                name=display,
                status=status,
                reward=_format_rewards(reward_map, day_index),
            )
        except (_AuthError, _RiskError, _RateLimitError):
            raise
        except Exception as exc:  # noqa: BLE001
            return GameResult(key=key, name=display, status=RESULT_FAILED, reason=str(exc))

    async def _cloud(
        self, client: httpx.AsyncClient, credential: dict[str, Any], account_name: str
    ) -> list[GameResult]:
        token = str(credential.get("cloudToken") or "").strip()
        user_id = str(credential.get("cloudUserId") or "").strip()
        device_id = str(
            credential.get("cloudDeviceId")
            or credential.get("deviceId")
            or _stable_device(user_id)
        ).strip()
        params: dict[str, Any] = {
            "appId": CLOUD_APP_ID,
            "deviceId": device_id,
            "deviceType": "Pixel 8",
            "deviceName": "Pixel 8",
            "t": str(int(time.time())),
            "channelId": CLOUD_CHANNEL_ID,
            "deviceModel": "Pixel 8",
            "deviceSys": "14",
            "version": CLOUD_APP_VERSION,
            "sdkVersion": CLOUD_SDK_VERSION,
            "network": "wifi",
            "bid": CLOUD_BID,
            "provider": "0",
            "idfa": "",
            "userId": user_id,
            "token": token,
        }
        params["sign"] = _md5_join(params, CLOUD_APP_KEY)
        key = f"{PLATFORM}:cloud"
        try:
            response = await self._send(client, "POST",
                CLOUD_USER_INFO_URL,
                headers={
                    "content-type": "application/x-www-form-urlencoded",
                    "user-agent": "okhttp/3.12.1",
                },
                data=params,
                timeout=self._timeout,
                resign=_resign_cloud_params,
            )
            data = _read_json(response, "云异环时长")
            result = data.get("result")
            if not _is_code(data.get("code"), 0) or not isinstance(result, dict):
                raise _api_error("云异环时长", response, data)
            gave = _to_optional_int(result.get("perDayFirstLoginGiveDuration"))
            remained = _to_optional_int(result.get("remainedDuration"))
            if remained is not None:
                credential["cloudRemainingDuration"] = str(remained)
            if gave is not None and gave > 0:
                return [
                    GameResult(
                        key=key,
                        name="云异环",
                        status=RESULT_SUCCESS,
                        reward=f"今日首登时长 {gave} 分钟，剩余 {remained if remained is not None else '未知'} 分钟",
                    )
                ]
            return [
                GameResult(
                    key=key,
                    name="云异环",
                    status=RESULT_SKIPPED,
                    reason="今日未检测到新增的云异环每日首登时长",
                )
            ]
        except (_AuthError, _RiskError, _RateLimitError):
            raise
        except Exception as exc:  # noqa: BLE001
            return [
                GameResult(
                    key=key,
                    name="云异环",
                    status=RESULT_FAILED,
                    reason=f"云异环时长查询失败：{exc}",
                    optional=True,
                )
            ]


def _role_issue(stage: str, response: httpx.Response | None, exc: Exception) -> str:
    text = str(exc).strip()
    if isinstance(exc, (_ApiError, ValueError)) and text:
        return text if len(text) <= 160 else text[:159] + "…"
    status = f"HTTP {response.status_code}，" if response is not None else ""
    return f"{stage}失败（{status}{type(exc).__name__}）"


def _is_already_signed(message: str) -> bool:
    return any(marker in message for marker in ("已签到", "已经签到", "重复签到", "请勿重复"))


def _extract_roles(value: Any) -> list[dict[str, Any]]:
    if value is None:
        return []
    if isinstance(value, list):
        items: list[dict[str, Any]] = []
        for item in value:
            if isinstance(item, dict):
                if item.get("roleId") or item.get("role_id") or item.get("roleID"):
                    items.append(item)
                else:
                    items.extend(_extract_roles(item))
        return items
    if isinstance(value, dict):
        if value.get("roleId") or value.get("role_id") or value.get("roleID"):
            return [value]
        # getGameRecordCard 的每条记录把角色嵌在 bindRoleInfo 里（外层才是 gameId），
        # 之前只查 roles/roleList/list 等旧字段导致异环角色完全解析不到。
        for key in (
            "roles",
            "roleList",
            "role_list",
            "list",
            "data",
            "items",
            "bindRoleInfo",
            "bind_role_info",
            "roleInfo",
            "role_info",
        ):
            if key in value:
                nested = _extract_roles(value[key])
                if nested:
                    parent_game_id = value.get("gameId") or value.get("game_id") or value.get("gameID")
                    if parent_game_id not in (None, ""):
                        nested = [
                            {
                                **item,
                                "gameId": item.get("gameId")
                                or item.get("game_id")
                                or item.get("gameID")
                                or parent_game_id,
                            }
                            for item in nested
                        ]
                    return nested
    return []


def _normalize_roles(items: list[dict[str, Any]]) -> list[dict[str, str]]:
    roles: list[dict[str, str]] = []
    for item in items:
        role_id = str(item.get("roleId") or item.get("role_id") or item.get("roleID") or "").strip()
        game_id = str(item.get("gameId") or item.get("game_id") or item.get("gameID") or "").strip()
        if not role_id or game_id not in GAME_IDS:
            continue
        role_name = next(
            (
                str(item.get(key)).strip()
                for key in ("roleName", "role_name", "nickname", "characterName", "name")
                if item.get(key) not in (None, "")
            ),
            "",
        )
        roles.append(
            {"gameId": game_id, "roleId": role_id, "roleName": role_name, "gameName": GAME_NAMES[game_id]}
        )
    return roles


def _dedupe(roles: list[dict[str, str]]) -> list[dict[str, str]]:
    seen: set[tuple[str, str]] = set()
    result: list[dict[str, str]] = []
    for role in roles:
        key = (role.get("gameId", ""), role.get("roleId", ""))
        if key in seen or not key[1]:
            continue
        seen.add(key)
        result.append(role)
    return result


def _to_optional_int(value: Any) -> int | None:
    if isinstance(value, bool) or value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _game_state_signed(state: dict[str, Any]) -> bool:
    for key in ("todaySign", "todaySigned", "isSign", "isSigned", "signed", "alreadySigned"):
        value = state.get(key)
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return value != 0
        if isinstance(value, str) and value.strip().lower() in {"1", "true", "yes", "signed", "already"}:
            return True
    return False


def _format_community_reward(value: Any) -> str:
    if isinstance(value, dict) and isinstance(value.get("data"), dict):
        value = value["data"]
    if not isinstance(value, dict):
        return ""
    parts: list[str] = []
    for key, label in (("exp", "经验"), ("goldCoin", "金币")):
        raw = value.get(key)
        if raw not in (None, "") and not isinstance(raw, bool):
            parts.append(f"{label}{raw}")
    return "、".join(parts)


def _reward_records(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, dict):
        for key in ("rewards", "rewardList", "list", "items"):
            if isinstance(value.get(key), list):
                return [item for item in value[key] if isinstance(item, dict)]
        if isinstance(value.get("data"), (dict, list)):
            return _reward_records(value["data"])
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    return []


def _format_rewards(payload: dict[str, Any], day_index: int) -> str:
    rewards = _reward_records(payload)
    if not rewards:
        return ""
    day = max(1, day_index + 1)
    dated = [
        reward
        for reward in rewards
        if any(_to_optional_int(reward.get(key)) == day for key in ("day", "days", "signDay"))
    ]
    selected = dated or ([rewards[day - 1]] if day <= len(rewards) else [])
    parts: list[str] = []
    for reward in selected:
        name = next(
            (
                str(reward.get(key)).strip()
                for key in ("name", "rewardName", "goodsName", "itemName")
                if reward.get(key) not in (None, "")
            ),
            "",
        )
        if not name:
            continue
        raw_count = next(
            (reward.get(key) for key in ("num", "count", "quantity") if reward.get(key) not in (None, "")),
            1,
        )
        count = raw_count if str(raw_count).strip() == "1" else raw_count
        parts.append(name if str(count) == "1" else f"{name}×{count}")
    return "、".join(parts)