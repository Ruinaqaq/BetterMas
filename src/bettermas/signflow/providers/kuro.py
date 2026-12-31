"""库街区签到 Provider：战双帕弥什 / 鸣潮游戏签到 + 库洛币社区打卡。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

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
    async_client,
    looks_like_ua_block,
    rate_limit_delay,
    swap_user_agent,
)
from .base import ProviderContext

logger = logging.getLogger("bettermas.signflow.providers.kuro")

PLATFORM = "kuro"
LABEL = "库街区"
UTC8 = timezone(timedelta(hours=8))
GAMES: dict[str, str] = {"2": "战双帕弥什", "3": "鸣潮"}

USER_INFO_URL = "https://api.kurobbs.com/user/mineV2"
ROLE_LIST_URL = "https://api.kurobbs.com/user/role/findRoleList"
SIGN_URL = "https://api.kurobbs.com/encourage/signIn/v2"
SIGN_RECORD_URL = "https://api.kurobbs.com/encourage/signIn/queryRecordV2"
COMMUNITY_SIGN_URL = "https://api.kurobbs.com/user/signIn"
TASK_PROCESS_URL = "https://api.kurobbs.com/encourage/level/getTaskProcess"
GOLD_URL = "https://api.kurobbs.com/encourage/gold/getTotalGold"
FORUM_LIST_URL = "https://api.kurobbs.com/forum/list"
POST_DETAIL_URL = "https://api.kurobbs.com/forum/getPostDetail"
LIKE_URL = "https://api.kurobbs.com/forum/like"
SHARE_TASK_URL = "https://api.kurobbs.com/encourage/level/shareTask"
SMS_CODE_URL = "https://api.kurobbs.com/user/getSmsCode"
SMS_LOGIN_URL = "https://api.kurobbs.com/user/sdkLogin"
KURO_CAPTCHA_ID = "3f7e2d848ce0cb7e7d019d621e556ce2"
SMS_PHONE_PATTERN = r"^1[3-9]\d{9}$"

BBS_UA = "okhttp/3.11.0"
BBS_FALLBACK_UA = "okhttp/4.12.0"
GAME_USER_AGENT = (
    "Mozilla/5.0 (Linux; Android 13; 2211133C Build/TKQ1.220905.001; wv) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/114.0.5735.131 "
    "Mobile Safari/537.36 Kuro/1.0.9 KuroGameBox/1.0.9"
)
GAME_FALLBACK_USER_AGENT = (
    "Mozilla/5.0 (Linux; Android 14; 23013RK75C Build/UKQ1.230804.001; wv) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/120.0.6099.144 "
    "Mobile Safari/537.36 Kuro/1.0.9 KuroGameBox/1.0.9"
)
# UA 风控兜底：主 UA 被 WAF/HTML 验证页拦截时，切到同客户端家族的备用 UA 重试一次。
UA_FALLBACKS: dict[str, str] = {
    BBS_UA: BBS_FALLBACK_UA,
    GAME_USER_AGENT: GAME_FALLBACK_USER_AGENT,
}


def _fallback_user_agent(headers: dict[str, str]) -> str:
    for key, value in headers.items():
        if key.lower() == "user-agent":
            return UA_FALLBACKS.get(str(value).strip(), "")
    return ""


BBS_HEADERS = {
    "Accept": "*/*",
    "Accept-Language": "zh-CN,zh-Hans;q=0.9",
    "User-Agent": BBS_UA,
    "Host": "api.kurobbs.com",
    "Connection": "keep-alive",
    "Content-Type": "application/x-www-form-urlencoded",
    "source": "android",
    "osversion": "Android",
    "model": "2211133C",
    "version": "2.2.0",
    "versioncode": "2200",
    "channelid": "1",
    "lang": "zh-Hans",
    "countrycode": "CN",
}
GAME_HEADERS = {
    **BBS_HEADERS,
    "Accept": "application/json, text/plain, */*",
    "Origin": "https://web-static.kurobbs.com",
    "X-Requested-With": "com.kurogame.kjq",
    "Sec-Fetch-Site": "same-site",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Dest": "empty",
    "User-Agent": GAME_USER_AGENT,
}
LOGIN_HEADERS = {**BBS_HEADERS, "version": "2.2.0", "versioncode": "2200"}
RISK_MARKERS = ("风控", "安全验证", "短信验证", "需要验证", "频繁", "captcha", "security", "risk")
COIN_TASK_LABELS = {"read": "浏览", "like": "点赞", "share": "分享"}


def _device_ids(token: str) -> tuple[str, str]:
    return (
        str(uuid.uuid3(uuid.NAMESPACE_URL, f"bettermas:kuro:devcode:{token}")),
        str(uuid.uuid3(uuid.NAMESPACE_URL, f"bettermas:kuro:distinct:{token}")),
    )


def parse_kuro_credential(raw: str) -> tuple[str, str, str]:
    value = str(raw or "").strip()
    if not value:
        raise ValueError("库街区 Token 为空")
    if value.startswith("{"):
        try:
            data = json.loads(value)
        except ValueError as exc:
            raise ValueError("库街区凭据 JSON 格式无效") from exc
        token = str(data.get("token") or "").strip()
        if not token:
            raise ValueError("库街区凭据缺少 Token")
        device, distinct = _device_ids(token)
        parts = (
            token,
            str(data.get("devCode") or device),
            str(data.get("distinctId") or distinct),
        )
    else:
        parts = (value, *_device_ids(value))
    if any(not part or any(ch < "!" or ch > "~" for ch in part) for part in parts):
        raise ValueError("库街区 Token 或设备标识格式无效")
    return parts


class _KuroAuthError(Exception):
    pass


class _KuroRiskError(Exception):
    pass


class _KuroRateLimitError(Exception):
    """HTTP 429 限流重试耗尽：可重试的平台失败，不等同于风控或验证码。"""


class KuroProvider:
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
            {"id": gid, "name": name, "key": f"{PLATFORM}:{gid}"}
            for gid, name in GAMES.items()
        ]

    def build_targets(self, account: AccountRecord) -> list[Target]:
        if not str(account.KuroToken or "").strip():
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
        raw = str(ctx.account.KuroToken or "").strip()
        if not raw:
            raise SignError("未配置库街区 Token", code=ERR_AUTH, retryable=False)
        try:
            token, dev_code, distinct_id = parse_kuro_credential(raw)
        except ValueError as exc:
            raise SignError(str(exc), code=ERR_AUTH, retryable=False) from exc
        enabled = [gid for gid in GAMES if ctx.account.switch(f"{PLATFORM}:{gid}", True)]
        coin_enabled = bool(getattr(ctx, "kuro_coin_enabled", False))
        if not enabled and not coin_enabled:
            return Outcome(
                results=[
                    GameResult(
                        key=PLATFORM,
                        name=LABEL,
                        status=RESULT_SKIPPED,
                        reason="已关闭全部库街区游戏的签到",
                    )
                ]
            )
        results: list[GameResult] = []
        try:
            async with async_client(
                transport=self._transport, timeout=self._timeout, proxy=self._proxy
            ) as client:
                headers = self._headers(BBS_HEADERS, token, dev_code, distinct_id)
                profile = await self._user_info(client, headers)
                user_id = profile["userId"]
                nick = profile.get("nickName") or user_id
                roles = await self._roles(
                    client, BBS_HEADERS, token, dev_code, distinct_id, user_id, enabled
                )
                signable = [r for r in roles if not r.get("queryError") and r["gameId"] in enabled]
                for role in roles:
                    if role.get("queryError"):
                        results.append(
                            GameResult(
                                key=f"{PLATFORM}:{role['gameId']}:error",
                                name=GAMES.get(role["gameId"], role["gameId"]),
                                status=RESULT_FAILED,
                                reason=str(role["queryError"]),
                            )
                        )
                for index, role in enumerate(signable):
                    game_id = role["gameId"]
                    game_name = GAMES[game_id]
                    result = await self._sign_role(
                        client, token, dev_code, distinct_id, user_id, role
                    )
                    results.append(result)
                    if index + 1 < len(signable):
                        await self._sleep(0.5)
                community = await self._community_sign(
                    client, BBS_HEADERS, token, dev_code, distinct_id
                )
                community.optional = True
                results.append(community)
                if coin_enabled:
                    results.append(
                        await self._coin_tasks(
                            client,
                            BBS_HEADERS,
                            token,
                            dev_code,
                            distinct_id,
                            user_id,
                        )
                    )
                return Outcome(results=results)
        except _KuroAuthError as exc:
            raise SignError(str(exc), code=ERR_AUTH, retryable=False) from exc
        except _KuroRateLimitError as exc:
            raise SignError(str(exc), code=ERR_PLATFORM, retryable=True) from exc
        except _KuroRiskError as exc:
            raise SignError(str(exc), code=ERR_CAPTCHA, retryable=True) from exc
        except httpx.HTTPError as exc:
            raise SignError(f"库街区网络请求失败：{exc.__class__.__name__}", code=ERR_NETWORK) from exc
        except SignError:
            raise
        except Exception as exc:  # noqa: BLE001
            if isinstance(exc, ValueError):
                raise SignError(f"库街区签到失败：{exc}", code=ERR_PLATFORM, retryable=True) from exc
            logger.exception("bettermas.signflow: 库街区签到内部异常")
            raise SignError(f"库街区签到内部异常：{exc.__class__.__name__}", code=ERR_PLATFORM) from exc

    def _headers(
        self, template: dict[str, str], token: str, dev_code: str, distinct_id: str
    ) -> dict[str, str]:
        headers = dict(template)
        headers.update({"token": token, "devcode": dev_code})
        if distinct_id:
            headers["distinct_id"] = distinct_id
        return headers

    # ── 短信验证码登录（库街区无扫码登录接口） ──

    async def send_login_sms(
        self,
        phone: str,
        verification: dict[str, Any],
        device: str,
        distinct: str,
    ) -> str:
        phone_value = str(phone or "").strip()
        if not re.fullmatch(SMS_PHONE_PATTERN, phone_value):
            raise ValueError("请输入有效的中国大陆手机号")
        if not isinstance(verification, dict):
            raise ValueError("请先完成人机验证")
        captcha_id = str(verification.get("captcha_id") or "").strip()
        if captcha_id != KURO_CAPTCHA_ID or not all(
            str(verification.get(key) or "").strip()
            for key in ("lot_number", "pass_token", "gen_time", "captcha_output")
        ):
            raise ValueError("人机验证数据无效，请重新验证")
        payload_for_geetest = {
            key: str(value)
            for key, value in verification.items()
            if isinstance(value, (str, int, float)) and str(value) != ""
        }
        headers = self._headers(LOGIN_HEADERS, "", str(device), str(distinct))
        async with async_client(
            transport=self._transport, timeout=self._timeout, proxy=self._proxy
        ) as client:
            response = await self._login_post(
                client,
                SMS_CODE_URL,
                headers,
                {
                    "mobile": phone_value,
                    "geeTestData": json.dumps(payload_for_geetest, ensure_ascii=False),
                },
                allow_ua_fallback=False,
            )
        self._check_login_response(response, "发送短信验证码")
        return "验证码已发送"

    async def login_with_sms(
        self,
        phone: str,
        code: str,
        device: str,
        distinct: str,
    ) -> str:
        phone_value = str(phone or "").strip()
        code_value = str(code or "").strip()
        if not re.fullmatch(SMS_PHONE_PATTERN, phone_value):
            raise ValueError("请输入有效的中国大陆手机号")
        if not re.fullmatch(r"\d{6}", code_value):
            raise ValueError("请输入六位短信验证码")
        headers = self._headers(LOGIN_HEADERS, "", str(device), str(distinct))
        async with async_client(
            transport=self._transport, timeout=self._timeout, proxy=self._proxy
        ) as client:
            response = await self._login_post(
                client,
                SMS_LOGIN_URL,
                headers,
                {
                    "mobile": phone_value,
                    "code": code_value,
                    "devCode": str(device),
                    "gameList": "",
                },
                allow_ua_fallback=False,
            )
        payload = self._check_login_response(response, "短信验证码登录")
        data = payload.get("data")
        if (
            not isinstance(data, dict)
            or not str(data.get("token") or "").strip()
            or not str(data.get("userId") or "").strip()
        ):
            raise ValueError("库街区登录未取得完整凭据")
        return json.dumps(
            {
                "token": str(data["token"]).strip(),
                "userId": str(data["userId"]).strip(),
                "devCode": str(device),
                "distinctId": str(distinct),
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )

    @staticmethod
    def _check_login_response(response: httpx.Response, stage: str) -> dict[str, Any]:
        try:
            payload = response.json()
        except ValueError as exc:
            raise ValueError(f"库街区{stage}响应无效，请稍后重试") from exc
        if not isinstance(payload, dict):
            raise ValueError(f"库街区{stage}响应格式无效")
        code = str(payload.get("code", "")).strip()
        message = str(payload.get("msg") or payload.get("message") or "").strip()
        if not response.is_success or code != "200":
            safe_code = code if code.isdigit() and len(code) <= 8 else "未知"
            raise ValueError(
                f"库街区{stage}未完成（code={safe_code}）"
                + (f"：{message}" if message and len(message) <= 80 else "，请检查验证码或稍后重试")
            )
        return payload

    async def _login_post(
        self,
        client: httpx.AsyncClient,
        url: str,
        headers: dict[str, str],
        data: dict[str, Any],
        *,
        allow_ua_fallback: bool = True,
    ) -> httpx.Response:
        """登录类请求：保持固定头，疑似被 UA 拦截时切备用 UA 再试一次。

        短信发送等非幂等接口必须传入 ``allow_ua_fallback=False``：5xx/空响应可能
        表示上游已经处理了请求，自动重试会造成重复发短信/重复登录。
        """

        attempts = [headers]
        fallback_ua = _fallback_user_agent(headers) if allow_ua_fallback else ""
        if fallback_ua:
            attempts.append(swap_user_agent(headers, fallback_ua))
        response: httpx.Response | None = None
        for index, attempt_headers in enumerate(attempts):
            response = await client.post(url, headers=attempt_headers, data=data)
            if index + 1 < len(attempts) and looks_like_ua_block(response):
                continue
            break
        assert response is not None
        return response

    async def _request(
        self,
        client: httpx.AsyncClient,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        data: dict[str, Any] | None = None,
        allow_already_signed: bool = False,
        accepted_codes: tuple[str, ...] = (),
        stage: str = "库街区请求",
    ) -> dict[str, Any]:
        header_candidates = [headers]
        fallback_ua = _fallback_user_agent(headers)
        if fallback_ua:
            header_candidates.append(swap_user_agent(headers, fallback_ua))
        response: httpx.Response | None = None
        for ua_index, attempt_headers in enumerate(header_candidates):
            kwargs: dict[str, Any] = {"headers": attempt_headers, "timeout": self._timeout}
            if data is not None:
                kwargs["data"] = data
            elif method.upper() == "POST":
                kwargs["content"] = ""
            for attempt in range(RATE_LIMIT_MAX_RETRIES + 1):
                response = await client.request(method, url, **kwargs)
                if response.status_code != 429:
                    break
                if attempt >= RATE_LIMIT_MAX_RETRIES:
                    raise _KuroRateLimitError("库街区请求触发频率限制（HTTP 429），重试后仍未恢复，请稍后再试")
                wait = rate_limit_delay(response, attempt)
                if wait > RATE_LIMIT_MAX_WAIT:
                    raise _KuroRateLimitError("库街区请求触发频率限制（HTTP 429），冷却等待超过 30 秒，请稍后再试")
                await self._sleep(wait)
            # HTTP 401 或 403 空响应（网关/风控直接拦截、无 JSON）不能当成普通解析错误吞掉，
            # 否则余额/奖励等可选查询会把鉴权失效静默成空文本。
            if response.status_code == 401 or (
                response.status_code == 403 and not (response.text or "").strip()
            ):
                raise _KuroAuthError("库街区 Token 已失效，请重新获取 Token")
            if ua_index + 1 < len(header_candidates) and looks_like_ua_block(response):
                logger.info(
                    "bettermas.signflow: 库街区请求响应疑似被 UA 拦截（HTTP %s），切换备用 UA 重试",
                    response.status_code,
                )
                continue
            break
        assert response is not None
        try:
            payload = response.json()
        except ValueError as exc:
            text = (response.text or "")[:512].lower()
            if any(marker in text for marker in ("captcha", "geetest", "安全验证", "风控", "challenge")):
                raise _KuroRiskError("库街区请求触发风控或安全验证，请稍后重试") from exc
            raise ValueError(
                f"库街区返回了非 JSON 响应（HTTP {response.status_code}），疑似风控或服务维护"
            ) from exc
        if not isinstance(payload, dict):
            raise ValueError("库街区返回了异常响应格式")
        code = str(payload.get("code", "")).strip()
        message = str(payload.get("msg") or payload.get("message") or "").strip()
        lowered = message.lower()
        if response.status_code == 403 and any(m in lowered for m in RISK_MARKERS):
            raise _KuroRiskError("库街区请求触发风控或安全验证（HTTP 403）")
        if response.status_code in (401, 403):
            raise _KuroAuthError("库街区 Token 已失效，请重新获取 Token")
        if not response.is_success:
            raise ValueError(f"{stage}失败（HTTP {response.status_code}，code={code}）：{message}")
        if (
            code == "200"
            or (allow_already_signed and code == "1511")
            or code in accepted_codes
        ):
            return payload
        if code == "220":
            if any(m in lowered for m in RISK_MARKERS):
                raise _KuroRiskError("库街区请求触发风控或安全验证（code=220）")
            raise _KuroAuthError("库街区 Token 已失效（code=220），请重新获取 Token")
        if code == "1513":
            raise _KuroAuthError("库街区用户信息异常（code=1513），请重新获取 Token")
        raise ValueError(f"{stage}失败（HTTP {response.status_code}，code={code}）：{message or '上游拒绝请求'}")

    async def _user_info(self, client: httpx.AsyncClient, headers: dict[str, str]) -> dict[str, str]:
        payload = await self._request(
            client, "POST", USER_INFO_URL, headers=headers, stage="获取库街区用户信息"
        )
        data = payload.get("data")
        if not isinstance(data, dict):
            raise ValueError("库街区用户信息响应格式无效")
        profile = data.get("mine") if isinstance(data.get("mine"), dict) else data
        user_id = profile.get("userId") or data.get("userId")
        if not user_id:
            raise ValueError("库街区用户信息缺少 userId")
        nick = profile.get("nickName") or profile.get("userName") or user_id
        return {"userId": str(user_id).strip(), "nickName": str(nick).strip()}

    async def _roles(
        self,
        client: httpx.AsyncClient,
        template: dict[str, str],
        token: str,
        dev_code: str,
        distinct_id: str,
        user_id: str,
        enabled: list[str],
    ) -> list[dict[str, Any]]:
        headers = self._headers(template, token, dev_code, distinct_id)
        roles: list[dict[str, Any]] = []
        for game_id in enabled:
            try:
                payload = await self._request(
                    client,
                    "POST",
                    ROLE_LIST_URL,
                    headers=headers,
                    data={"gameId": game_id, "userId": user_id},
                    stage=f"获取{GAMES[game_id]}角色",
                )
                raw = _extract_records(payload.get("data"))
                for item in raw:
                    reported = str(item.get("gameId") or item.get("game_id") or game_id).strip()
                    if reported != game_id:
                        continue
                    role_id = str(item.get("roleId") or item.get("role_id") or "").strip()
                    if not role_id:
                        continue
                    roles.append(
                        {
                            "gameId": game_id,
                            "roleId": role_id,
                            "serverId": str(item.get("serverId") or item.get("server_id") or ""),
                            "roleName": str(item.get("roleName") or item.get("role_name") or ""),
                        }
                    )
            except (_KuroAuthError, _KuroRiskError, _KuroRateLimitError):
                raise
            except Exception as exc:  # noqa: BLE001
                roles.append({"gameId": game_id, "queryError": str(exc)})
        return roles

    async def _sign_role(
        self,
        client: httpx.AsyncClient,
        token: str,
        dev_code: str,
        distinct_id: str,
        user_id: str,
        role: dict[str, Any],
    ) -> GameResult:
        game_id = role["gameId"]
        game_name = GAMES.get(game_id, game_id)
        key = f"{PLATFORM}:{game_id}:{role['roleId']}"
        headers = self._headers(GAME_HEADERS, token, dev_code, distinct_id)
        body = {
            "gameId": game_id,
            "serverId": role.get("serverId", ""),
            "roleId": role.get("roleId", ""),
            "userId": user_id,
            "reqMonth": datetime.now(tz=UTC8).strftime("%m"),
        }
        try:
            payload = await self._request(
                client,
                "POST",
                SIGN_URL,
                headers=headers,
                data=body,
                allow_already_signed=True,
                stage=f"{game_name}签到",
            )
        except (_KuroAuthError, _KuroRiskError, _KuroRateLimitError) as exc:
            # 认证 / 风控直接向上抛出，由引擎标记登录失效或等待周期结束
            raise type(exc)(str(exc)) from exc
        except Exception as exc:  # noqa: BLE001
            return GameResult(key=key, name=game_name, status=RESULT_FAILED, reason=str(exc))
        code = str(payload.get("code", "")).strip()
        reward = await self._sign_reward(client, token, dev_code, distinct_id, role, user_id)
        if not reward:
            data = payload.get("data")
            if isinstance(data, dict) and data.get("rewardName"):
                reward = f"{data['rewardName']}x{data.get('rewardCnt', 1)}"
        if code == "200":
            return GameResult(key=key, name=game_name, status=RESULT_SUCCESS, reward=reward)
        return GameResult(key=key, name=game_name, status=RESULT_ALREADY, reward=reward)

    async def _sign_reward(
        self,
        client: httpx.AsyncClient,
        token: str,
        dev_code: str,
        distinct_id: str,
        role: dict[str, Any],
        user_id: str,
    ) -> str:
        try:
            payload = await self._request(
                client,
                "POST",
                SIGN_RECORD_URL,
                headers=self._headers(GAME_HEADERS, token, dev_code, distinct_id),
                data={
                    "gameId": role["gameId"],
                    "serverId": role.get("serverId", ""),
                    "roleId": role["roleId"],
                    "userId": user_id,
                },
                stage="获取库街区签到奖励",
            )
        except Exception:
            return ""
        records = payload.get("data")
        if not isinstance(records, list):
            return ""
        today = datetime.now(tz=UTC8).strftime("%Y-%m-%d")
        rewards: list[str] = []
        for record in records:
            if not isinstance(record, dict):
                continue
            if str(record.get("sigInDate") or "").split(" ", 1)[0] != today:
                continue
            name = str(record.get("goodsName") or "").strip()
            if name:
                reward = f"{name}x{record.get('goodsNum', 1)}"
                if reward not in rewards:
                    rewards.append(reward)
        return "、".join(rewards)

    async def _community_sign(
        self,
        client: httpx.AsyncClient,
        template: dict[str, str],
        token: str,
        dev_code: str,
        distinct_id: str,
    ) -> GameResult:
        key = f"{PLATFORM}:community"
        try:
            payload = await self._request(
                client,
                "POST",
                COMMUNITY_SIGN_URL,
                headers=self._headers(template, token, dev_code, distinct_id),
                data={"gameId": "2"},
                allow_already_signed=True,
                stage="库街区社区打卡",
            )
        except (_KuroAuthError, _KuroRiskError, _KuroRateLimitError):
            raise
        except Exception as exc:  # noqa: BLE001
            return GameResult(
                key=key, name="库街区社区打卡", status=RESULT_FAILED, reason=str(exc), optional=True
            )
        code = str(payload.get("code", "")).strip()
        coins = 0
        data = payload.get("data")
        rewards = data.get("gainVoList") if isinstance(data, dict) else None
        if isinstance(rewards, list):
            for reward in rewards:
                if isinstance(reward, dict) and str(reward.get("gainTyp")) == "2":
                    amount = str(reward.get("gainValue") or "")
                    if amount.isdecimal():
                        coins += int(amount)
        reward = f"库洛币x{coins}" if coins else ""
        if code == "1511":
            return GameResult(
                key=key, name="库街区社区打卡", status=RESULT_ALREADY, reward=reward, optional=True
            )
        return GameResult(
            key=key, name="库街区社区打卡", status=RESULT_SUCCESS, reward=reward, optional=True
        )

    # ── 库洛币每日任务：浏览 3 篇 / 点赞 5 次 / 分享 1 次（社区打卡另计） ─────

    async def _coin_tasks(
        self,
        client: httpx.AsyncClient,
        template: dict[str, str],
        token: str,
        dev_code: str,
        distinct_id: str,
        user_id: str,
    ) -> GameResult:
        key = f"{PLATFORM}:coin"
        name = "库洛币获取"
        headers = self._headers(template, token, dev_code, distinct_id)
        try:
            progress = await self._task_progress(client, headers)
            plan = {
                kind: progress[kind]
                for kind in ("read", "share", "like")
                if progress.get(kind) is not None
            }
            if all(value <= 0 for value in plan.values()):
                gold_text = await self._gold_text(client, headers)
                return GameResult(
                    key=key,
                    name=name,
                    status=RESULT_ALREADY,
                    reason="今日库洛币任务已完成",
                    reward=gold_text,
                    optional=True,
                )
            errors: list[str] = []
            posts: list[dict[str, Any]] = []
            page = 0
            cursor = 0
            for kind in ("read", "share", "like"):
                remaining = plan.get(kind)
                if remaining is None:
                    continue
                while remaining and remaining > 0:
                    if cursor >= len(posts):
                        page += 1
                        if page > 3:
                            errors.append(
                                f"{COIN_TASK_LABELS[kind]}任务未完成：帖子列表已用尽"
                            )
                            break
                        try:
                            posts.extend(
                                await self._forum_posts(
                                    client, headers, page_index=page
                                )
                            )
                        except (_KuroAuthError, _KuroRiskError, _KuroRateLimitError):
                            raise
                        except Exception as exc:  # noqa: BLE001
                            errors.append(f"{COIN_TASK_LABELS[kind]}任务失败：{exc}")
                            break
                        if cursor >= len(posts):
                            errors.append(
                                f"{COIN_TASK_LABELS[kind]}任务未完成：帖子列表为空"
                            )
                            break
                    post = posts[cursor]
                    cursor += 1
                    if kind == "like" and (
                        post.get("liked")
                        or not post.get("userId")
                        or post.get("userId") == user_id
                    ):
                        continue
                    try:
                        action_code = await self._coin_action(
                            client, headers, kind, post
                        )
                    except (_KuroAuthError, _KuroRiskError, _KuroRateLimitError):
                        raise
                    except Exception as exc:  # noqa: BLE001
                        errors.append(f"{COIN_TASK_LABELS[kind]}任务失败：{exc}")
                        continue
                    if action_code == "522":
                        continue
                    await self._sleep(3.0 if kind in ("read", "share") else 1.0)
                    try:
                        current = (await self._task_progress(client, headers)).get(kind)
                    except (_KuroAuthError, _KuroRiskError, _KuroRateLimitError):
                        raise
                    except Exception as exc:  # noqa: BLE001
                        errors.append(f"{COIN_TASK_LABELS[kind]}进度查询失败：{exc}")
                        break
                    if current is None:
                        errors.append(f"{COIN_TASK_LABELS[kind]}任务进度缺失")
                        break
                    if current >= remaining:
                        errors.append(
                            f"{COIN_TASK_LABELS[kind]}任务未被服务确认（剩余 {remaining} → {current}）"
                        )
                        break
                    remaining = current
            gold_text = await self._gold_text(client, headers)
            if errors:
                return GameResult(
                    key=key,
                    name=name,
                    status=RESULT_FAILED,
                    reason="；".join(errors),
                    reward=gold_text,
                    optional=True,
                )
            return GameResult(
                key=key,
                name=name,
                status=RESULT_SUCCESS,
                reward=gold_text,
                optional=True,
            )
        except _KuroAuthError:
            raise
        except _KuroRateLimitError as exc:
            return GameResult(
                key=key,
                name=name,
                status=RESULT_FAILED,
                reason=str(exc),
                optional=True,
            )
        except _KuroRiskError as exc:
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

    async def _task_progress(
        self, client: httpx.AsyncClient, headers: dict[str, str]
    ) -> dict[str, int]:
        payload = await self._request(
            client,
            "POST",
            TASK_PROCESS_URL,
            headers=headers,
            data={"gameId": "0"},
            stage="获取库街区社区任务进度",
        )
        data = payload.get("data")
        tasks = data.get("dailyTask") if isinstance(data, dict) else None
        if not isinstance(tasks, list):
            raise ValueError("库街区社区任务进度格式无效")
        progress: dict[str, int] = {}
        for item in tasks:
            if not isinstance(item, dict):
                continue
            remark = str(item.get("remark") or item.get("taskName") or "")
            kind = None
            if "签到" in remark:
                kind = "signin"
            elif "浏览" in remark or "阅读" in remark:
                kind = "read"
            elif "点赞" in remark:
                kind = "like"
            elif "分享" in remark:
                kind = "share"
            if not kind:
                continue
            need = _as_int(item.get("needActionTimes"))
            complete = _as_int(item.get("completeTimes")) or 0
            if need is None:
                need = 1 if kind in ("signin", "share") else (3 if kind == "read" else 5)
            progress[kind] = max(0, need - complete)
        if not progress:
            raise ValueError("未识别到库街区社区任务进度")
        return progress

    async def _forum_posts(
        self,
        client: httpx.AsyncClient,
        headers: dict[str, str],
        *,
        page_index: int = 1,
    ) -> list[dict[str, Any]]:
        payload = await self._request(
            client,
            "POST",
            FORUM_LIST_URL,
            headers=headers,
            data={
                "forumId": "10",
                "gameId": "3",
                "pageIndex": str(page_index),
                "pageSize": "20",
                "searchType": "1",
                "timeType": "0",
            },
            stage="获取库街区帖子列表",
        )
        data = payload.get("data")
        items: list[Any] = []
        if isinstance(data, dict):
            for field in ("postList", "list", "posts"):
                value = data.get(field)
                if isinstance(value, list):
                    items = value
                    break
        posts: list[dict[str, Any]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            post_id = item.get("postId") or item.get("id")
            if not post_id:
                continue
            posts.append(
                {
                    "postId": str(post_id),
                    "userId": str(item.get("userId") or ""),
                    "liked": bool(
                        item.get("isLike")
                        or item.get("liked")
                        or item.get("likeFlag")
                    ),
                }
            )
        if not posts:
            raise ValueError("库街区未返回可浏览的帖子")
        return posts

    async def _coin_action(
        self,
        client: httpx.AsyncClient,
        headers: dict[str, str],
        kind: str,
        post: dict[str, Any],
    ) -> str:
        post_id = str(post.get("postId") or "")
        if kind == "read":
            payload = await self._request(
                client,
                "POST",
                POST_DETAIL_URL,
                headers=headers,
                data={
                    "postId": post_id,
                    "isOnlyPublisher": "0",
                    "showOrderType": "2",
                },
                accepted_codes=("522",),
                stage="浏览库街区帖子",
            )
        elif kind == "like":
            payload = await self._request(
                client,
                "POST",
                LIKE_URL,
                headers=headers,
                data={
                    "postId": post_id,
                    "gameId": "3",
                    "forumId": "10",
                    "likeType": "1",
                    "operateType": "1",
                    "postType": "1",
                    "postCommentId": "0",
                    "postCommentReplyId": "0",
                    "toUserId": str(post.get("userId") or "0"),
                },
                accepted_codes=("522",),
                stage="点赞库街区帖子",
            )
        else:
            payload = await self._request(
                client,
                "POST",
                SHARE_TASK_URL,
                headers=headers,
                data={"postId": post_id, "gameId": "3"},
                accepted_codes=("522",),
                stage="分享库街区帖子",
            )
        return str(payload.get("code", "")).strip()

    async def _gold_text(
        self, client: httpx.AsyncClient, headers: dict[str, str]
    ) -> str:
        try:
            payload = await self._request(
                client,
                "POST",
                GOLD_URL,
                headers=headers,
                stage="查询库洛币余额",
            )
        except (_KuroAuthError, _KuroRiskError, _KuroRateLimitError):
            raise
        except Exception:  # noqa: BLE001
            return ""
        data = payload.get("data")
        if not isinstance(data, dict):
            return ""
        amount = _as_int(data.get("goldNum"))
        return f"库洛币 {amount}" if amount is not None else ""


def _as_int(value: Any) -> int | None:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _extract_records(value: Any) -> list[dict[str, Any]]:
    if value is None:
        return []
    if isinstance(value, list):
        result: list[dict[str, Any]] = []
        for item in value:
            if isinstance(item, dict):
                if any(item.get(k) for k in ("roleId", "role_id", "roleID")):
                    result.append(item)
                else:
                    result.extend(_extract_records(item))
        return result
    if isinstance(value, dict):
        if any(value.get(k) for k in ("roleId", "role_id", "roleID")):
            return [value]
        for key in ("roles", "roleList", "role_list", "list", "data", "roleInfo", "role"):
            if key in value:
                nested = _extract_records(value[key])
                if nested:
                    return nested
    return []