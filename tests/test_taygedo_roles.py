"""塔吉多角色发现回归测试：`getGameRecordCard` 的 `bindRoleInfo` 嵌套角色解析与错误不再静默。

全部使用 httpx.MockTransport，不发起真实网络请求。
"""

from __future__ import annotations

import asyncio
import importlib
import importlib.util
import json
import sys
import types
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest

SRC_DIR = Path(__file__).resolve().parents[1] / "src" / "bettermas" / "signflow"


@pytest.fixture(scope="module")
def sf():
    package_name = "_bettermas_signflow_roles_testpkg"
    spec = importlib.util.spec_from_file_location(
        package_name,
        SRC_DIR / "__init__.py",
        submodule_search_locations=[str(SRC_DIR)],
    )
    assert spec is not None and spec.loader is not None
    package = importlib.util.module_from_spec(spec)
    sys.modules[package_name] = package
    spec.loader.exec_module(package)

    modules = types.SimpleNamespace()
    modules.package = package
    modules.taygedo = importlib.import_module(f"{package_name}.providers.taygedo")
    modules.accounts = importlib.import_module(f"{package_name}.accounts")
    modules.providers = importlib.import_module(f"{package_name}.providers")
    modules.state = importlib.import_module(f"{package_name}.state")
    yield modules
    for name in [n for n in list(sys.modules) if n.startswith(package_name)]:
        sys.modules.pop(name, None)


def _noop_sleep(_seconds):
    async def _inner():
        return None

    return _inner()


def _json(payload, status=200):
    return httpx.Response(status, json=payload)


def _ctx(sf, account):
    target = sf.state.Target(
        id=f"{account.uid}:taygedo",
        name=account.name,
        provider="taygedo",
        account_uid=account.uid,
        account_name=account.name,
    )
    return sf.providers.ProviderContext(
        provider="taygedo",
        account=account,
        target=target,
        update_token=lambda field, value: None,
        mark_coin_blocked=lambda day: None,
    )


def _token(extra: dict | None = None) -> str:
    payload = {
        "accessToken": "acc-token",
        "refreshToken": "ref-token",
        "uid": "10001",
        "deviceId": "dev-1",
    }
    if extra:
        payload.update(extra)
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def test_taygedo_extract_roles_bind_role_info(sf):
    """Issue #7：getGameRecordCard 的角色位于 bindRoleInfo 内，且外层才带 gameId。"""
    tg = sf.taygedo
    raw = [
        {
            "gameId": 1289,
            "gameName": "异环",
            "bindRoleInfo": {"roleId": 123456789, "roleName": "异环角色"},
        },
        {
            "gameId": "1256",
            "gameName": "幻塔",
            "bindRoleInfo": {"gameId": "1256", "roleId": "role-ht", "roleName": "幻塔角色"},
        },
        {
            "gameId": "1256",
            "bindRoleInfo": {"roleId": "role-ht-2", "roleName": "幻塔角色2"},
        },
    ]
    roles = tg._extract_roles(raw)
    normalized = tg._normalize_roles(roles)
    assert [(r["gameId"], r["roleId"], r["roleName"]) for r in normalized] == [
        ("1289", "123456789", "异环角色"),
        ("1256", "role-ht", "幻塔角色"),
        ("1256", "role-ht-2", "幻塔角色2"),
    ]


def test_taygedo_sign_with_nested_bind_role_info(sf):
    """完整签到流程：getGameRecordCard 返回嵌套异环角色时，社区签到和游戏签到均应执行。"""
    tg = sf.taygedo
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        seen.append(path)
        if path == "/apihub/api/getGameRecordCard":
            return _json(
                {
                    "code": 0,
                    "data": [
                        {
                            "gameId": 1289,
                            "gameName": "异环",
                            "bindRoleInfo": {"roleId": 123456789, "roleName": "异环角色"},
                        },
                        {
                            "gameId": "1256",
                            "gameName": "幻塔",
                            "bindRoleInfo": {"roleId": "role-ht", "roleName": "幻塔角色"},
                        },
                    ],
                }
            )
        if path == "/usercenter/api/v2/getGameRoles":
            raise AssertionError("存在角色卡时不应回退 getGameRoles")
        if path == "/apihub/api/signin":
            form = parse_qs(request.content.decode())
            return _json(
                {"code": 0, "msg": "ok", "data": {"exp": 10, "goldCoin": 5}}
                if form["communityId"][0] == "2"
                else {"code": 0, "msg": "ok", "data": {"exp": 5, "goldCoin": 2}}
            )
        if path == "/apihub/awapi/signin/state":
            game_id = request.url.params.get("gameId")
            if game_id == "1289":
                return _json({"code": 0, "data": {"todaySign": False, "days": 1}})
            return _json({"code": 0, "data": {"todaySign": True, "days": 2}})
        if path == "/apihub/awapi/sign/rewards":
            game_id = request.url.params.get("gameId")
            if game_id == "1289":
                return _json(
                    {
                        "code": 0,
                        "data": [
                            {"day": 1, "name": "星声", "num": 10},
                            {"day": 2, "name": "星声", "num": 20},
                        ],
                    }
                )
            return _json(
                {
                    "code": 0,
                    "data": [
                        {"day": 1, "name": "赤核", "num": 1},
                        {"day": 2, "name": "赤核", "num": 2},
                    ],
                }
            )
        if path == "/apihub/awapi/sign":
            form = parse_qs(request.content.decode())
            assert form == {"gameId": ["1289"], "roleId": ["123456789"]}
            return _json({"code": 0, "msg": "成功"})
        raise AssertionError(f"unexpected request {request.method} {request.url}")

    provider = tg.TaygedoProvider(
        transport=httpx.MockTransport(handler), sleep=_noop_sleep
    )
    account = sf.accounts.AccountRecord(
        uid="acc-tg-role", name="塔吉多账号", TaygedoToken=_token()
    )
    outcome = asyncio.run(provider.sign(_ctx(sf, account)))
    rows = outcome.results
    assert [row.name for row in rows] == [
        "幻塔社区签到",
        "异环社区签到",
        "异环·异环角色",
        "幻塔·幻塔角色",
    ]
    by_name = {row.name: row for row in rows}
    assert by_name["异环社区签到"].status == sf.state.RESULT_SUCCESS
    assert by_name["幻塔社区签到"].status == sf.state.RESULT_SUCCESS
    assert by_name["异环·异环角色"].status == sf.state.RESULT_SUCCESS
    assert by_name["异环·异环角色"].reward == "星声×20"
    assert by_name["幻塔·幻塔角色"].status == sf.state.RESULT_ALREADY
    assert "/usercenter/api/v2/getGameRoles" not in seen


def test_taygedo_role_discovery_error_not_silent(sf):
    """角色发现非鉴权失败时，应输出明确失败结果，而不是静默跳过并标记完成。"""
    tg = sf.taygedo

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/apihub/api/getGameRecordCard":
            return httpx.Response(500, text="upstream error")
        if path == "/usercenter/api/v2/getGameRoles":
            if request.url.params.get("gameId") == "1256":
                return httpx.Response(502, text="bad gateway")
            return _json({"code": 0, "data": []})
        raise AssertionError(f"unexpected request {request.method} {request.url}")

    provider = tg.TaygedoProvider(
        transport=httpx.MockTransport(handler), sleep=_noop_sleep
    )
    account = sf.accounts.AccountRecord(
        uid="acc-tg-role-err", name="塔吉多账号", TaygedoToken=_token()
    )
    outcome = asyncio.run(provider.sign(_ctx(sf, account)))
    rows = outcome.results
    assert [row.name for row in rows] == ["幻塔·角色", "异环·角色"]
    assert all(row.status == sf.state.RESULT_FAILED for row in rows)
    assert all("塔吉多角色信息获取失败" in row.reason for row in rows)
    assert all("HTTP 500" in row.reason for row in rows)
    assert any("HTTP 502" in row.reason for row in rows)


def test_taygedo_role_discovery_401_raises_auth(sf):
    """角色发现返回 HTTP 401 空响应时应识别为鉴权错误，不得吞掉当成无角色。"""
    tg = sf.taygedo

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401)

    provider = tg.TaygedoProvider(
        transport=httpx.MockTransport(handler), sleep=_noop_sleep
    )
    account = sf.accounts.AccountRecord(
        uid="acc-tg-role-401",
        name="塔吉多账号",
        TaygedoToken=_token({"refreshToken": ""}),
    )
    with pytest.raises(sf.state.SignError) as exc_info:
        asyncio.run(provider.sign(_ctx(sf, account)))
    assert exc_info.value.code == sf.state.ERR_AUTH
    assert exc_info.value.retryable is False


def test_taygedo_read_json_403_is_auth(sf):
    tg = sf.taygedo
    with pytest.raises(tg._AuthError):
        tg._read_json(httpx.Response(403), "阶段")


def test_taygedo_unbound_game_reports_explicit_skipped(sf):
    """开启的游戏未绑定角色时应给出明确跳过行（即使还开启了云异环）。"""
    tg = sf.taygedo

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/apihub/api/getGameRecordCard":
            return _json(
                {
                    "code": 0,
                    "data": [
                        {
                            "gameId": "1289",
                            "bindRoleInfo": {"roleId": "role-yh", "roleName": "异环角色"},
                        }
                    ],
                }
            )
        if path == "/apihub/api/signin":
            return _json({"code": 0, "data": {"exp": 1, "goldCoin": 1}})
        if path == "/apihub/awapi/signin/state":
            return _json({"code": 0, "data": {"todaySign": True, "days": 1}})
        if path == "/apihub/awapi/sign/rewards":
            return _json({"code": 0, "data": [{"day": 1, "name": "一"}]})
        if request.url.host == "user.laohu.com" and path == "/cloud/game/getUserInfo":
            return _json({"code": 0, "result": {"perDayFirstLoginGiveDuration": 0, "remainedDuration": 120}})
        raise AssertionError(f"unexpected request {request.method} {request.url}")

    provider = tg.TaygedoProvider(
        transport=httpx.MockTransport(handler), sleep=_noop_sleep
    )
    account = sf.accounts.AccountRecord(
        uid="acc-tg-unbound",
        name="塔吉多账号",
        TaygedoToken=_token({"cloudToken": "ct", "cloudUserId": "cu"}),
        game_switches={"taygedo:cloud": True},
    )
    outcome = asyncio.run(provider.sign(_ctx(sf, account)))
    rows = {row.name: row for row in outcome.results}
    assert rows["幻塔·角色"].status == sf.state.RESULT_SKIPPED
    assert rows["幻塔·角色"].reason == "塔吉多未绑定该游戏角色"
    assert rows["异环社区签到"].status == sf.state.RESULT_SUCCESS
    assert rows["异环·异环角色"].status == sf.state.RESULT_ALREADY
    assert rows["云异环"].status == sf.state.RESULT_SKIPPED


def test_taygedo_role_fallback_risk_not_swallowed(sf):
    """评审建议 2：getGameRoles 兜底分支返回风控时，应向上抛出而不是转成普通 issue。"""
    tg = sf.taygedo

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/apihub/api/getGameRecordCard":
            return _json({"code": 0, "data": []})
        if path == "/usercenter/api/v2/getGameRoles":
            return _json({"code": 1, "msg": "触发风控，请稍后再试"})
        raise AssertionError(f"unexpected request {request.method} {request.url}")

    provider = tg.TaygedoProvider(
        transport=httpx.MockTransport(handler), sleep=_noop_sleep
    )
    account = sf.accounts.AccountRecord(
        uid="acc-tg-role-risk",
        name="塔吉多账号",
        TaygedoToken=_token(),
    )
    with pytest.raises(sf.state.SignError) as exc_info:
        asyncio.run(provider.sign(_ctx(sf, account)))
    assert exc_info.value.code == sf.state.ERR_CAPTCHA
    assert exc_info.value.retryable is True


def test_taygedo_role_fallback_rate_limit_is_retryable_platform(sf):
    tg = sf.taygedo

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/apihub/api/getGameRecordCard":
            return _json({"code": 0, "data": []})
        if path == "/usercenter/api/v2/getGameRoles":
            return _json({"code": 429, "msg": "请求过于频繁，请稍后再试"})
        raise AssertionError(f"unexpected request {request.method} {request.url}")

    provider = tg.TaygedoProvider(
        transport=httpx.MockTransport(handler), sleep=_noop_sleep
    )
    account = sf.accounts.AccountRecord(
        uid="acc-tg-role-rate-limit",
        name="塔吉多账号",
        TaygedoToken=_token(),
    )
    with pytest.raises(sf.state.SignError) as exc_info:
        asyncio.run(provider.sign(_ctx(sf, account)))
    assert exc_info.value.code == sf.state.ERR_PLATFORM
    assert exc_info.value.retryable is True
    assert "限流" in str(exc_info.value)