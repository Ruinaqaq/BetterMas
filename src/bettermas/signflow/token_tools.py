from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Mapping
from typing import Any

logger = logging.getLogger("bettermas.signflow.tokens")

# 凭据字段 -> (平台标识, 中文标签, 是否支持自动刷新)
TOKEN_PLATFORMS: dict[str, tuple[str, str, bool]] = {
    "SklandToken": ("skland", "森空岛", True),
    "MiyousheToken": ("miyoushe", "米游社", True),
    "CloudGenshinToken": ("cloud_genshin", "云原神", False),
    "KuroToken": ("kuro", "库街区", False),
    "TaygedoToken": ("taygedo", "塔吉多", True),
}

TAYGEDO_PASSWORD_LOGIN_URL = "https://user.laohu.com/openApi/secureLogin"
_LAOHU_PASSWORD_USER_AGENT = (
    "LaohuSDK/4.327.0 (android os 14;mobile manufacturer Google; model Pixel 6)"
)


class _RefreshFailure(ValueError):
    """刷新阶段的失败，消息可直接展示给用户（不含凭据原文）。"""


# ==================== 本地格式校验 ====================


def _validate_skland(raw: str) -> dict[str, str]:
    from .providers import skland

    credential = skland.parse_credential(raw)
    for field in ("oauthToken", "token", "cred"):
        if any(character.isspace() for character in credential[field]):
            raise ValueError(f"森空岛凭据字段 {field} 不应包含空格或换行")
    if bool(credential["cred"]) != bool(credential["token"]):
        raise ValueError("森空岛统一凭据必须同时包含 cred 和 token")
    if not credential["oauthToken"] and not credential["cred"]:
        raise ValueError("森空岛凭据缺少 OAuth Token 或 cred/token")
    return credential


def _validate_miyoushe(raw: str) -> None:
    from .providers import miyoushe

    cookies = miyoushe.parse_cookie(raw)
    if not cookies:
        raise ValueError("米游社 Cookie 为空")
    miyoushe._ensure_aliases(cookies)
    if not miyoushe.get_stuid(cookies):
        raise ValueError("Cookie 缺少 UID 字段")
    if str(cookies.get("cookie_token") or "").strip():
        return
    stoken = str(cookies.get("stoken") or cookies.get("stoken_v2") or "").strip()
    mid = str(cookies.get("mid") or "").strip()
    if stoken and mid:
        return
    if stoken:
        raise ValueError("stoken Cookie 缺少 mid 字段")
    raise ValueError("Cookie 缺少认证字段（cookie_token 或 stoken）")


def _validate_cloud_genshin(raw: str) -> None:
    if any(ord(character) < 32 or ord(character) == 127 for character in raw):
        raise ValueError("云原神 combo token 不应包含控制字符")
    value = raw.strip(" ")
    if not value:
        raise ValueError("云原神 combo token 不能为空")
    if len(value) < 20 or len(value) > 4096:
        raise ValueError("云原神 combo token 长度无效")


def _validate_kuro(raw: str) -> None:
    from .providers import kuro

    kuro.parse_kuro_credential(raw)


def _validate_taygedo(raw: str) -> dict[str, Any]:
    from .providers import taygedo

    credential = taygedo.parse_credential(raw)
    if not credential:
        raise ValueError("塔吉多凭据不能为空")
    has_community = bool(
        credential.get("refreshToken") or credential.get("accessToken")
    )
    has_cloud_token = bool(credential.get("cloudToken"))
    has_cloud_user = bool(credential.get("cloudUserId"))
    if has_cloud_token != has_cloud_user:
        raise ValueError("云异环凭据必须同时包含 cloudToken 和 cloudUserId")
    if not has_community and not has_cloud_token:
        raise ValueError("塔吉多凭据缺少 refreshToken/accessToken 或 cloudToken/cloudUserId")
    return credential


_VALIDATORS = {
    "SklandToken": _validate_skland,
    "MiyousheToken": _validate_miyoushe,
    "CloudGenshinToken": _validate_cloud_genshin,
    "KuroToken": _validate_kuro,
    "TaygedoToken": _validate_taygedo,
}

_REFRESH_HINTS = {
    "SklandToken": "",
    "MiyousheToken": "",
    "CloudGenshinToken": "云原神凭据暂不支持自动刷新，请在帐号管理中重新获取",
    "KuroToken": "库街区凭据暂不支持自动刷新，请在帐号管理中使用短信登录重新获取",
    "TaygedoToken": "",
}


def token_item(field: str, raw: str) -> dict[str, Any]:
    """生成单个平台的凭据状态条目。"""

    platform, label, refreshable = TOKEN_PLATFORMS[field]
    hint = _REFRESH_HINTS.get(field, "")
    item: dict[str, Any] = {
        "field": field,
        "platform": platform,
        "platformLabel": label,
        "configured": bool(raw),
        "valid": False,
        "refreshable": False,
        "refreshHint": hint,
        "message": "",
    }
    if not raw:
        item["message"] = "尚未配置"
        return item
    validator = _VALIDATORS.get(field)
    if validator is None:
        item["message"] = "该平台暂不支持本地校验"
        return item
    try:
        details = validator(raw)
    except ValueError as error:
        item["message"] = str(error)
        return item
    item["valid"] = True
    item["refreshable"] = bool(refreshable)
    item["message"] = "凭据格式有效"
    if field == "TaygedoToken" and isinstance(details, dict):
        if not details.get("refreshToken"):
            item["refreshable"] = False
            item["refreshHint"] = "塔吉多凭据缺少 refreshToken，无法自动刷新，请重新登录"
    elif field == "SklandToken" and isinstance(details, dict):
        if not details.get("cred") and not details.get("oauthToken"):
            item["refreshable"] = False
    elif field == "MiyousheToken":
        cookies = None
        try:
            from .providers import miyoushe

            cookies = miyoushe.parse_cookie(raw)
        except Exception:  # noqa: BLE001
            cookies = {}
        if cookies is not None:
            stoken = str(cookies.get("stoken") or cookies.get("stoken_v2") or "").strip()
            mid = str(cookies.get("mid") or "").strip()
            if not (stoken and mid):
                item["refreshable"] = False
                item["refreshHint"] = "米游社凭据缺少 stoken 或 mid，无法自动刷新，请重新登录"
    return item


def validate_manual_token(field: str, raw: str) -> dict[str, Any]:
    """校验用户手动填写的凭据（仅本地格式检查，不访问上游）。"""

    if field not in TOKEN_PLATFORMS:
        raise ValueError(f"未知的凭据字段：{field}")
    value = str(raw or "").strip()
    item = token_item(field, value)
    if not value:
        item["valid"] = False
        item["refreshable"] = False
        item["message"] = "凭据不能为空"
        return item
    if len(value) < 8:
        item["valid"] = False
        item["refreshable"] = False
        item["message"] = "凭据长度过短，请粘贴完整凭据"
        return item
    if not item["valid"]:
        return item
    try:
        if field == "SklandToken":
            from .providers import skland

            credential = skland.parse_credential(value)
            for key in ("oauthToken", "cred", "token"):
                component = str(credential.get(key) or "").strip()
                if component and len(component) < 8:
                    raise ValueError(f"森空岛凭据字段 {key} 长度过短")
        elif field == "MiyousheToken":
            from .providers import miyoushe

            cookies = miyoushe.parse_cookie(value)
            miyoushe._ensure_aliases(cookies)
            auth_values = [
                str(cookies.get(key) or "").strip()
                for key in ("cookie_token", "stoken", "stoken_v2")
            ]
            if not any(len(auth) >= 8 for auth in auth_values if auth):
                raise ValueError("米游社认证字段长度过短")
        elif field == "KuroToken":
            from .providers import kuro

            token_value = kuro.parse_kuro_credential(value)[0]
            if len(token_value) < 8:
                raise ValueError("库街区 Token 长度过短")
        elif field == "TaygedoToken":
            from .providers import taygedo

            credential = taygedo.parse_credential(value)
            auth_values = [
                str(credential.get(key) or "").strip()
                for key in ("refreshToken", "accessToken", "cloudToken")
            ]
            if not any(len(auth) >= 8 for auth in auth_values if auth):
                raise ValueError("塔吉多凭据字段长度过短")
    except ValueError as error:
        item["valid"] = False
        item["refreshable"] = False
        item["message"] = str(error)
        return item
    return item


def validate_manual_tokens(tokens: Mapping[str, Any]) -> dict[str, Any]:
    """批量校验用户手动填写的凭据，忽略空值与未知字段。"""

    items: dict[str, dict[str, Any]] = {}
    for field in TOKEN_PLATFORMS:
        if field not in tokens:
            continue
        raw = tokens.get(field)
        if raw is None:
            continue
        value = str(raw).strip()
        if not value:
            continue
        items[field] = validate_manual_token(field, value)
    return {
        "items": items,
        "valid": all(bool(item.get("valid")) for item in items.values()),
    }


def summarize_refresh_result(items: list[dict[str, Any]]) -> dict[str, Any]:
    changed = [item for item in items if item.get("changed")]
    failed = [item for item in items if not item.get("refreshed")]
    unchanged = [
        item
        for item in items
        if item.get("refreshed") and not item.get("changed")
    ]

    def failure_text(item: dict[str, Any]) -> str:
        label = str(item.get("platformLabel") or item.get("field") or "凭据")
        message = str(item.get("message") or "刷新失败")
        return f"{label}：{message}"

    if failed and changed:
        tone = "warn"
        message = (
            f"已更新 {len(changed)} 项凭据，另有 {len(failed)} 项失败："
            + "；".join(failure_text(item) for item in failed)
        )
    elif failed:
        tone = "fail"
        message = "；".join(failure_text(item) for item in failed)
    elif changed:
        tone = "ok"
        message = f"已更新 {len(changed)} 项凭据"
    else:
        tone = "ok"
        message = "凭据仍然有效，无需更新"
    return {
        "tone": tone,
        "message": message,
        "total": len(items),
        "changed": len(changed),
        "unchanged": len(unchanged),
        "failed": len(failed),
    }


def account_credential_status(account: Any) -> dict[str, Any]:
    """盘点单个账号下全部凭据字段的状态（本地格式校验，不访问上游）。"""

    items = [token_item(field, account.token(field)) for field in TOKEN_PLATFORMS]
    configured = [item for item in items if item["configured"]]
    return {
        "uid": str(getattr(account, "uid", "") or ""),
        "name": str(getattr(account, "name", "") or ""),
        "enabled": bool(getattr(account, "enabled", True)),
        "items": items,
        "summary": {
            "configured": len(configured),
            "valid": len([item for item in configured if item["valid"]]),
            "invalid": len([item for item in configured if not item["valid"]]),
            "refreshable": len(
                [item for item in configured if item["refreshable"] and item["valid"]]
            ),
        },
    }


# ==================== 凭据刷新 ====================


async def _refresh_skland(raw: str, transport: Any, proxy: str | None) -> str:
    from .providers import skland

    credential = _validate_skland(raw)
    async with skland.async_client(transport=transport, timeout=30.0, proxy=proxy) as client:
        try:
            await skland._sync_server_time(client)
        except Exception:  # noqa: BLE001
            logger.debug("bettermas.signflow.tokens: 森空岛服务器时间同步失败，继续刷新")
        device = await skland._device_id(client)
        provider = skland.SklandProvider(transport=transport, proxy=proxy)
        if credential["cred"] and credential["token"]:
            try:
                updated = await provider._refresh(client, credential)
            except skland._RateLimitError:
                raise _RefreshFailure("森空岛刷新请求过于频繁，请稍后再试") from None
            except Exception as exc:  # noqa: BLE001
                if not credential["oauthToken"]:
                    message = str(exc).strip() or "森空岛凭据刷新失败，请重新登录"
                    raise _RefreshFailure(message) from None
                logger.info("bettermas.signflow.tokens: 森空岛 signToken 续期失败，改用 OAuth Token 重新换取 cred")
                updated = await _skland_issue(provider, client, device, credential)
        else:
            updated = await _skland_issue(provider, client, device, credential)
    return skland.serialize_credential(updated)


async def _skland_issue(provider: Any, client: Any, device: str, credential: dict[str, str]) -> dict[str, str]:
    from .providers import skland

    oauth_token = str(credential.get("oauthToken") or "").strip()
    if not oauth_token:
        raise _RefreshFailure("森空岛凭据缺少 OAuth Token，无法自动刷新，请重新登录")
    try:
        issued = await provider._issue_credential(client, device, oauth_token)
    except skland._RateLimitError as exc:
        raise _RefreshFailure(str(exc) or "森空岛刷新请求过于频繁，请稍后再试") from None
    if credential.get("userId") and not issued.get("userId"):
        issued = {**issued, "userId": credential["userId"]}
    return issued


async def _refresh_miyoushe(raw: str, transport: Any, proxy: str | None) -> str:
    from .providers import miyoushe as mod

    _validate_miyoushe(raw)
    session = mod.build_session(raw)
    cookies = dict(session.cookies)
    stoken = str(cookies.get("stoken") or cookies.get("stoken_v2") or "").strip()
    if stoken.startswith("v2_"):
        cookies["stoken"] = stoken
    mid = str(cookies.get("mid") or "").strip()
    if not stoken or not mid:
        raise _RefreshFailure("米游社凭据缺少 stoken 或 mid，无法自动刷新，请重新登录")
    provider = mod.MiyousheProvider(transport=transport, proxy=proxy)
    device_id = session.device_id or mod.default_device_id(stoken + mid)
    refreshed: dict[str, str]
    async with provider._client() as client:
        try:
            token, uid = await provider._derive_cookie_token(
                client, stoken, mid, session.uid, device_id
            )
            refreshed = {"cookie_token": token}
            if uid:
                for key in ("stuid", "ltuid", "account_id", "login_uid"):
                    if not cookies.get(key):
                        cookies[key] = uid
        except mod._RefreshFailed:
            try:
                refreshed = await provider._exchange_web_cookies(
                    client, stoken, mid, session.uid, device_id
                )
            except mod._RefreshFailed as exc:
                raise _RefreshFailure(str(exc) or "米游社凭据刷新失败，请重新登录") from None
    fresh_token = str(
        refreshed.get("cookie_token") or refreshed.get("cookie_token_v2") or ""
    ).strip()
    if not fresh_token:
        raise _RefreshFailure("米游社凭据刷新失败：上游未返回 cookie_token")
    merged = dict(cookies)
    for key, value in refreshed.items():
        if value:
            merged[key] = value
    merged["cookie_token"] = fresh_token
    mod._ensure_aliases(merged)
    return mod.merge_cookie_update(raw, mod.build_cookie(merged))


async def _refresh_taygedo(raw: str, transport: Any, proxy: str | None) -> str:
    from .providers import taygedo as mod

    credential = mod.parse_credential(raw)
    if not credential:
        raise _RefreshFailure("塔吉多凭据不能为空")
    if not str(credential.get("refreshToken") or "").strip():
        raise _RefreshFailure("塔吉多凭据缺少 refreshToken，无法自动刷新，请重新登录")
    provider = mod.TaygedoProvider(transport=transport, proxy=proxy)
    try:
        async with mod.async_client(transport=transport, timeout=30.0, proxy=proxy) as client:
            updated = await provider._refresh(client, credential)
    except mod._RateLimitError as exc:
        raise _RefreshFailure(str(exc) or "塔吉多刷新请求过于频繁，请稍后再试") from None
    except mod._AuthError as exc:
        raise _RefreshFailure(str(exc) or "塔吉多凭据已失效，请重新登录") from None
    return mod.serialize_credential(updated)


async def refresh_field(
    field: str,
    raw: str,
    *,
    transport: Any = None,
    proxy: str | None = None,
) -> str:
    """按凭据字段分派刷新实现，返回序列化后的新凭据。"""

    if field == "SklandToken":
        return await _refresh_skland(raw, transport, proxy)
    if field == "MiyousheToken":
        return await _refresh_miyoushe(raw, transport, proxy)
    if field == "TaygedoToken":
        return await _refresh_taygedo(raw, transport, proxy)
    if field in TOKEN_PLATFORMS:
        raise _RefreshFailure(_REFRESH_HINTS.get(field) or "该凭据暂不支持自动刷新")
    raise _RefreshFailure(f"未知的凭据字段：{field}")


# ==================== 塔吉多账号密码登录 ====================


def _laohu_password_params(device_id: str, phone: str, password: str) -> dict[str, str]:
    from .providers import taygedo as mod

    data: dict[str, str] = {
        "adm": "",
        "appId": mod.LAOHU_SMS_APP_ID,
        "bid": mod.LAOHU_SMS_BID,
        "channelId": mod.LAOHU_SMS_CHANNEL_ID,
        "deviceId": device_id,
        "deviceModel": "Pixel 6",
        "deviceName": "Pixel 6",
        "deviceSys": "14",
        "deviceType": "Pixel 6",
        "idfa": "",
        "mac": "",
        "sdkVersion": "4.327.0",
        "t": str(int(time.time() * 1000)),
        "version": "17",
        "password": mod._aes_base64_encode(password),
        "username": mod._aes_base64_encode(phone),
    }
    data["sign"] = mod._md5_join(data, mod.LAOHU_SMS_SECRET)
    return data


async def login_taygedo_with_password(
    phone: str,
    password: str,
    *,
    existing_raw: str = "",
    device_id: str | None = None,
    transport: Any = None,
    proxy: str | None = None,
) -> str:
    """用塔吉多（老狐）账号密码一次性换取签到凭据；不保存密码。"""

    from .providers import taygedo as mod

    phone_value = str(phone or "").strip()
    password_value = str(password or "")
    if not phone_value:
        raise ValueError("请输入塔吉多账号或手机号")
    if not password_value:
        raise ValueError("请输入塔吉多密码")
    try:
        credential = mod.parse_credential(existing_raw) if existing_raw else {}
    except ValueError:
        credential = {}
    login_device_id = str(
        device_id or credential.get("deviceId") or mod._stable_device(phone_value)
    ).strip()
    provider = mod.TaygedoProvider(transport=transport, proxy=proxy)
    async with mod.async_client(transport=transport, timeout=30.0, proxy=proxy) as client:
        data = _laohu_password_params(login_device_id, phone_value, password_value)
        try:
            response = await provider._send(
                client,
                "POST",
                TAYGEDO_PASSWORD_LOGIN_URL,
                headers={
                    "content-type": "application/x-www-form-urlencoded;charset=UTF-8",
                    "user-agent": _LAOHU_PASSWORD_USER_AGENT,
                    "robot-auth-type": "2",
                },
                data=data,
                allow_ua_fallback=False,
            )
            payload = mod._read_json(response, "塔吉多账号密码登录")
        except mod._RateLimitError as exc:
            raise ValueError(str(exc)) from None
        result = payload.get("result") if isinstance(payload.get("result"), dict) else {}
        laohu_token = str(result.get("token") or "").strip()
        laohu_user_id = str(result.get("userId") or "").strip()
        if not (response.is_success and laohu_token and laohu_user_id):
            message = " ".join(
                item
                for item in (
                    str(payload.get("msg") or "").strip(),
                    str(payload.get("message") or "").strip(),
                )
                if item
            )
            if message and len(message) <= 80:
                raise ValueError(f"塔吉多账号密码登录失败：{message}")
            raise ValueError("塔吉多账号密码登录失败，请检查账号或密码是否正确")
        user_center = await provider._user_center_login(
            client, laohu_token, laohu_user_id, login_device_id
        )
    credential.update(
        {
            "accessToken": user_center["accessToken"],
            "refreshToken": user_center["refreshToken"],
            "uid": user_center["uid"],
            "deviceId": login_device_id,
            "gameId": credential.get("gameId") or mod.DEFAULT_GAME_ID,
            "cloudToken": laohu_token,
            "cloudUserId": laohu_user_id,
            "cloudDeviceId": login_device_id,
        }
    )
    return mod.serialize_credential(credential)


__all__ = [
    "TOKEN_PLATFORMS",
    "account_credential_status",
    "login_taygedo_with_password",
    "refresh_field",
    "token_item",
    "validate_manual_token",
    "validate_manual_tokens",
]
