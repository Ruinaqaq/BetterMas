"""向专项插件提供森空岛绑定与明日方舟干员练度，凭据读写留在 BetterMas。

MAA 专项通过 ``signflow.skland.roles`` / ``signflow.skland.progression`` 调用；
只返回角色标识、昵称与养成所需练度字段，不暴露 Token 明文。
"""

from __future__ import annotations

import asyncio
import hashlib
import time
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any

import httpx

from .accounts import AccountRecord
from .providers._common import async_client
from .providers.skland import (
    BINDING_URL,
    PLAYER_INFO_URL,
    SIGNED_PROFILES,
    _AuthExpired,
    _RateLimitError,
    _UaState,
    _cred_by_code,
    _device_id,
    _grant_code,
    _refresh_sign_token,
    _signed_request,
    _sync_server_time,
    _update_server_clock,
    parse_credential,
    serialize_credential,
    session_lock,
)
from .service import SignFlowService

_SUCCESS_TTL = 300.0
_FAILURE_TTL = 60.0
Snapshot = tuple[dict[str, object], int]


class _CredentialConflict(ValueError):
    """查询期间账号被替换、删除或用户修改了凭据。"""


@dataclass
class _Entry:
    expires: float
    snapshot: Snapshot | None
    retain: bool


@dataclass
class _AccountCache:
    fingerprint: bytes
    roles: dict[str, str] = field(default_factory=dict)
    roles_expire: float = 0.0
    progress: dict[str, _Entry] = field(default_factory=dict)


def _roles(bindings: list[dict[str, Any]]) -> dict[str, str]:
    """只保留明日方舟角色；无 appCode 的分组里排除带 roleId/roles 的条目。"""

    result: dict[str, str] = {}
    for entry in bindings:
        if (
            entry.get("roleId")
            or entry.get("role_id")
            or isinstance(entry.get("roles"), list)
        ):
            continue
        uid = str(entry.get("uid") or "").strip()
        if uid.isascii() and uid.isdecimal():
            name = (
                entry.get("nickName")
                or entry.get("nickname")
                or entry.get("name")
                or ""
            )
            result[uid] = str(name).strip() or uid
    return result


def _rows(value: object) -> list[dict[str, Any]]:
    return (
        [item for item in value if isinstance(item, dict)]
        if isinstance(value, list)
        else []
    )


def _progression(payload: dict[str, Any]) -> dict[str, object]:
    """只保留养成需要的字段，排除玩家资料、仓库和其他无关数据。"""

    chars: list[dict[str, object]] = []
    for char in _rows(payload.get("chars")):
        if not char.get("charId"):
            continue
        item: dict[str, object] = {
            key: char[key]
            for key in ("charId", "evolvePhase", "level", "mainSkillLvl")
            if key in char
        }
        for key, fields in (
            ("skills", ("id", "specializeLevel")),
            ("equip", ("id", "level", "locked")),
        ):
            item[key] = [
                {field: row[field] for field in fields if field in row}
                for row in _rows(char.get(key))
            ]
        chars.append(item)
    if not chars:
        raise ValueError("森空岛没有返回干员练度")
    return {"chars": chars}


class ArknightsService:
    """与签到共用账号库和森空岛会话锁的只读查询服务（带短时缓存）。"""

    def __init__(
        self,
        service: SignFlowService,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 30.0,
        sleep=asyncio.sleep,
        proxy: str | None = None,
        monotonic: Any = time.monotonic,
        wall_clock: Any = time.time,
    ) -> None:
        self._service = service
        self._transport = transport
        self._timeout = timeout
        self._sleep = sleep
        self._proxy = proxy
        self._monotonic = monotonic
        self._wall_clock = wall_clock
        self._cache: dict[str, _AccountCache] = {}

    # ── 账号 / 缓存 ─────────────────────────────────────────────────────────

    def _credential(self, uid: str) -> str:
        account: AccountRecord | None = self._service.accounts.get(uid)
        return str(account.token("SklandToken") or "") if account is not None else ""

    def _account_cache(self, uid: str, raw: str) -> _AccountCache:
        fingerprint = hashlib.sha256(raw.encode("utf-8")).digest()
        cache = self._cache.get(uid)
        if cache is None or cache.fingerprint != fingerprint:
            cache = self._cache[uid] = _AccountCache(fingerprint)
        return cache

    # ── 森空岛请求 ──────────────────────────────────────────────────────────

    async def _authorize(
        self, client: httpx.AsyncClient, oauth_token: str, device: str
    ) -> dict[str, str]:
        grant = await _grant_code(client, oauth_token, device, sleep=self._sleep)
        data = await _cred_by_code(client, grant, device, sleep=self._sleep)
        return parse_credential(
            {
                "oauthToken": oauth_token,
                "token": data.get("token"),
                "cred": data.get("cred"),
                "userId": data.get("userId"),
            }
        )

    async def _refresh(
        self,
        client: httpx.AsyncClient,
        device: str,
        credential: dict[str, str],
    ) -> dict[str, str]:
        del device
        # 刷新 signToken 只需要 cred，不需要签名或 dId
        response, data = await _refresh_sign_token(
            client, credential["cred"], self._timeout, sleep=self._sleep
        )
        payload = data["data"]
        _update_server_clock(response, data)
        return parse_credential({**credential, "token": payload["token"]})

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
                return await self._refresh(client, device, credential), False
            except _RateLimitError:
                # 续期限流是临时平台故障，不是凭据失效；继续上抛为可重试失败。
                raise
            except Exception:  # noqa: BLE001 - 续期失败时退回用 OAuth Token 重签
                pass
        if credential["oauthToken"]:
            return (
                await self._authorize(client, credential["oauthToken"], device),
                True,
            )
        raise _AuthExpired("森空岛登录凭据已失效，请重新登录", relogin=True)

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
            groups: Any = data
        elif isinstance(data, dict):
            groups = data.get("list")
            if groups is None and data.get("appCode"):
                groups = [data]
            elif groups is None and isinstance(data.get("bindingList"), list):
                groups = [
                    {"appCode": app_code, "bindingList": data["bindingList"]}
                ]
            elif groups is None and isinstance(data.get("binding_list"), list):
                groups = [
                    {"appCode": app_code, "binding_list": data["binding_list"]}
                ]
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

    async def _player_info(
        self,
        client: httpx.AsyncClient,
        credential: dict[str, str],
        device: str,
        game_uid: str,
        ua: _UaState | None = None,
    ) -> dict[str, Any]:
        payload = await self._signed_get(
            client, f"{PLAYER_INFO_URL}?uid={game_uid}", credential, device, ua
        )
        data = payload.get("data")
        return data if isinstance(data, dict) else {}

    async def _fetch(
        self,
        uid: str,
        raw: str,
        cache: _AccountCache,
        game_uid: str = "",
    ) -> Snapshot | None:
        """调用方已持有森空岛会话锁；轮换 Token 后按旧值比较并回写。"""

        async with async_client(
            transport=self._transport,
            timeout=self._timeout,
            proxy=self._proxy,
        ) as client:
            await _sync_server_time(client)
            device = await _device_id(client)
            credential = parse_credential(raw)
            if not credential["cred"] or not credential["token"]:
                if not credential["oauthToken"]:
                    raise ValueError("森空岛凭据缺少 OAuth Token 或 cred/token")
                credential = await self._authorize(
                    client, credential["oauthToken"], device
                )

            ua = _UaState()

            async def fetch_once(
                cred: dict[str, str],
            ) -> tuple[dict[str, str] | None, dict[str, object] | None]:
                need_roles = (
                    not game_uid
                    or cache.roles_expire <= self._monotonic()
                    or game_uid not in cache.roles
                )
                roles: dict[str, str] | None = None
                if need_roles:
                    entries = await self._bindings(client, cred, device, "arknights", ua)
                    roles = _roles(entries)
                known_roles = roles if roles is not None else cache.roles
                snapshot: dict[str, object] | None = None
                if game_uid and game_uid in known_roles:
                    detail = await self._player_info(client, cred, device, game_uid, ua)
                    snapshot = _progression(detail)
                return roles, snapshot

            roles: dict[str, str] | None = None
            snapshot: dict[str, object] | None = None
            reissued = False
            try:
                try:
                    roles, snapshot = await fetch_once(credential)
                except _AuthExpired as exc:
                    credential, reissued = await self._recover_credential(
                        client, device, credential, relogin=exc.relogin
                    )
                    ua.index = 0
                    try:
                        roles, snapshot = await fetch_once(credential)
                    except _AuthExpired as retry_exc:
                        if reissued or not credential["oauthToken"]:
                            raise
                        # signToken 续期后仍被拒（例如续期成功后变成 10002），说明 cred
                        # 本身也失效了：用 OAuth Token 重签一次再重试。
                        credential = await self._authorize(
                            client, credential["oauthToken"], device
                        )
                        reissued = True
                        ua.index = 0
                        roles, snapshot = await fetch_once(credential)
            except _AuthExpired as exc:
                # 凭据恢复后仍报鉴权失效：疑似 UA/风控被拦，切换备用 UA 档案兜底重试
                if len(SIGNED_PROFILES) <= 1:
                    raise
                for index in range(1, len(SIGNED_PROFILES)):
                    ua.index = index
                    try:
                        roles, snapshot = await fetch_once(credential)
                        break
                    except _AuthExpired:
                        if index == len(SIGNED_PROFILES) - 1:
                            raise exc

            serialized = serialize_credential(credential)
            if serialized != raw:
                outcome = self._service.accounts.update_token_if_unchanged(
                    uid, "SklandToken", raw, serialized
                )
                if outcome in {"missing", "conflict"}:
                    raise _CredentialConflict("查询期间账号已变更")
                cache.fingerprint = hashlib.sha256(serialized.encode("utf-8")).digest()

            if roles is not None:
                cache.roles = roles
                cache.roles_expire = (
                    self._monotonic() + _SUCCESS_TTL if roles else 0.0
                )
                cache.progress = {
                    key: value
                    for key, value in cache.progress.items()
                    if key in cache.roles
                }

            if self._credential(uid) != serialized:
                raise _CredentialConflict("查询期间账号已变更")
            if snapshot is None or not game_uid:
                return None
            return snapshot, int(self._wall_clock())

    # ── 对外接口 ────────────────────────────────────────────────────────────

    async def roles(self) -> list[dict[str, str]]:
        """列出全部已配置森空岛凭据账号的明日方舟角色；单账号失败跳过。"""

        result: list[dict[str, str]] = []
        for account in self._service.accounts.all():
            uid = account.uid
            raw = str(account.token("SklandToken") or "").strip()
            if not raw:
                self._cache.pop(uid, None)
                continue
            async with session_lock():
                current = self._credential(uid)
                if not current:
                    self._cache.pop(uid, None)
                    continue
                cache = self._account_cache(uid, current)
                if cache.roles_expire <= self._monotonic():
                    try:
                        await self._fetch(uid, current, cache)
                    except asyncio.CancelledError:
                        raise
                    except Exception:  # noqa: BLE001 - 单账号失败不影响其他账号
                        if self._credential(uid) != current:
                            self._cache.pop(uid, None)
                        continue
                result.extend(
                    {
                        "account_uid": uid,
                        "game_uid": game_uid,
                        "name": name,
                    }
                    for game_uid, name in cache.roles.items()
                )
        return result

    async def progression(
        self,
        account_uid: str,
        game_uid: str,
        *,
        force: bool = False,
        fallback_to_cached: bool = False,
    ) -> Snapshot | None:
        """返回指定角色练度与采集时间；缓存 5 分钟，失败 1 分钟内不重复请求。"""

        if not game_uid or not game_uid.isascii() or not game_uid.isdecimal():
            return None
        async with session_lock():
            raw = self._credential(account_uid)
            if not raw:
                self._cache.pop(account_uid, None)
                return None
            cache = self._account_cache(account_uid, raw)
            previous = cache.progress.get(game_uid)
            if (
                not force
                and previous is not None
                and previous.expires > self._monotonic()
            ):
                return deepcopy(previous.snapshot)
            try:
                snapshot = await self._fetch(
                    account_uid, raw, cache, game_uid
                )
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - 用于判断可回退缓存与新凭据
                current = self._credential(account_uid)
                if (
                    not current
                    or hashlib.sha256(current.encode("utf-8")).digest()
                    != cache.fingerprint
                ):
                    self._cache.pop(account_uid, None)
                    return None
                snapshot = None
            if (
                game_uid not in cache.roles
                and cache.roles_expire > self._monotonic()
            ):
                return None
            ttl = _SUCCESS_TTL if snapshot is not None else _FAILURE_TTL
            retain = False
            if (
                snapshot is None
                and previous is not None
                and previous.snapshot is not None
                and game_uid in cache.roles
                and (
                    fallback_to_cached
                    or (not force and previous.retain)
                )
            ):
                snapshot = previous.snapshot
                retain = True
            cache.progress[game_uid] = _Entry(
                self._monotonic() + ttl, snapshot, retain
            )
            return deepcopy(snapshot)