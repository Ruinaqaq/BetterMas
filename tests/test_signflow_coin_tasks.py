"""签到扩展能力测试：库洛币任务、塔塔币任务、塔吉多 402 刷新、云异环文案识别。

全部使用 httpx.MockTransport，不发起真实网络请求、不触发真实任务。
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
    package_name = "_bettermas_signflow_coin_testpkg"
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
    modules.kuro = importlib.import_module(f"{package_name}.providers.kuro")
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


def _ctx(sf, provider_name, account):
    target = sf.state.Target(
        id=f"{account.uid}:{provider_name}",
        name=account.name,
        provider=provider_name,
        account_uid=account.uid,
        account_name=account.name,
    )
    return sf.providers.ProviderContext(
        provider=provider_name,
        account=account,
        target=target,
        update_token=lambda field, value: None,
        mark_coin_blocked=lambda day: None,
    )


# ── 库街区库洛币任务 ──────────────────────────────────────────────────────────


def test_kuro_coin_tasks_when_games_closed(sf):
    ku = sf.kuro
    task_state = {"signin": 0, "read": 0, "like": 0, "share": 0}
    calls: list[str] = []

    def progress():
        return {
            "code": "200",
            "data": {
                "dailyTask": [
                    {"remark": "用户签到", "needActionTimes": 1, "completeTimes": task_state["signin"]},
                    {"remark": "浏览3篇帖子", "needActionTimes": 3, "completeTimes": task_state["read"]},
                    {"remark": "点赞5次", "needActionTimes": 5, "completeTimes": task_state["like"]},
                    {"remark": "分享1次帖子", "needActionTimes": 1, "completeTimes": task_state["share"]},
                ]
            },
        }

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        calls.append(path)
        if path == "/user/mineV2":
            return _json({"code": "200", "data": {"mine": {"userId": "9001", "nickName": "K"}}})
        if path == "/user/signIn":
            task_state["signin"] = 1
            return _json(
                {
                    "code": "200",
                    "data": {"gainVoList": [{"gainTyp": "2", "gainValue": "10"}]},
                }
            )
        if path == "/encourage/level/getTaskProcess":
            return _json(progress())
        if path == "/forum/list":
            return _json(
                {
                    "code": "200",
                    "data": {
                        "postList": [
                            {
                                "postId": f"p{i}",
                                "userId": f"u{i}",
                                "isLike": False,
                            }
                            for i in range(1, 13)
                        ]
                    },
                }
            )
        if path == "/forum/getPostDetail":
            form = parse_qs(request.content.decode("utf-8"))
            assert form["postId"][0]
            task_state["read"] += 1
            return _json({"code": "200", "data": {}})
        if path == "/forum/like":
            task_state["like"] += 1
            return _json({"code": "200", "data": None})
        if path == "/encourage/level/shareTask":
            task_state["share"] += 1
            return _json({"code": "200", "data": None})
        if path == "/encourage/gold/getTotalGold":
            return _json({"code": "200", "data": {"goldNum": 520}})
        raise AssertionError(f"unexpected request {request.method} {request.url}")

    provider = ku.KuroProvider(
        transport=httpx.MockTransport(handler), sleep=_noop_sleep
    )
    account = sf.accounts.AccountRecord(
        uid="acc-kuro-coin",
        name="库街区账号",
        KuroToken="kuro-jwt",
        game_switches={"kuro:2": False, "kuro:3": False},
    )
    ctx = _ctx(sf, "kuro", account)
    ctx.kuro_coin_enabled = True
    outcome = asyncio.run(provider.sign(ctx))
    rows = {row.name: row for row in outcome.results}
    assert set(rows) == {"库街区社区打卡", "库洛币获取"}
    assert rows["库街区社区打卡"].status == sf.state.RESULT_SUCCESS
    assert rows["库街区社区打卡"].reward == "库洛币x10"
    assert rows["库洛币获取"].status == sf.state.RESULT_SUCCESS
    assert rows["库洛币获取"].reward == "库洛币 520"
    assert rows["库洛币获取"].optional is True
    assert task_state == {"signin": 1, "read": 3, "like": 5, "share": 1}
    assert "/user/role/findRoleList" not in calls


def test_kuro_coin_tasks_already_done(sf):
    ku = sf.kuro
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        calls.append(path)
        if path == "/user/mineV2":
            return _json({"code": "200", "data": {"mine": {"userId": "9002"}}})
        if path == "/user/signIn":
            return _json({"code": "1511", "msg": "今日已签到", "data": {}})
        if path == "/encourage/level/getTaskProcess":
            return _json(
                {
                    "code": "200",
                    "data": {
                        "dailyTask": [
                            {"remark": "用户签到", "needActionTimes": 1, "completeTimes": 1},
                            {"remark": "浏览3篇帖子", "needActionTimes": 3, "completeTimes": 3},
                            {"remark": "点赞5次", "needActionTimes": 5, "completeTimes": 5},
                            {"remark": "分享1次帖子", "needActionTimes": 1, "completeTimes": 1},
                        ]
                    },
                }
            )
        if path == "/encourage/gold/getTotalGold":
            return _json({"code": "200", "data": {"goldNum": 88}})
        raise AssertionError(f"unexpected request {request.method} {request.url}")

    provider = ku.KuroProvider(
        transport=httpx.MockTransport(handler), sleep=_noop_sleep
    )
    account = sf.accounts.AccountRecord(
        uid="acc-kuro-done",
        name="库街区账号",
        KuroToken="kuro-jwt",
        game_switches={"kuro:2": False, "kuro:3": False},
    )
    ctx = _ctx(sf, "kuro", account)
    ctx.kuro_coin_enabled = True
    outcome = asyncio.run(provider.sign(ctx))
    rows = {row.name: row for row in outcome.results}
    assert rows["库洛币获取"].status == sf.state.RESULT_ALREADY
    assert rows["库洛币获取"].reason == "今日库洛币任务已完成"
    assert rows["库洛币获取"].reward == "库洛币 88"
    assert "/forum/list" not in calls


# ── 塔吉多塔塔币任务 ──────────────────────────────────────────────────────────


def _taygedo_token() -> str:
    return json.dumps(
        {
            "accessToken": "acc-token",
            "refreshToken": "ref-token",
            "uid": "10001",
            "deviceId": "dev-1",
            "cloudToken": "laohu-token",
            "cloudUserId": "8888",
            "cloudDeviceId": "dev-1",
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


def test_taygedo_coin_tasks_flow(sf):
    tg = sf.taygedo
    task_state = {"signin": 0, "browse": 0, "like": 0, "share": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/apihub/api/getGameRecordCard":
            return _json({"code": 0, "data": []})
        if path == "/usercenter/api/v2/getGameRoles":
            return _json({"code": 0, "data": []})
        if path == "/apihub/api/getUserTasks":
            return _json(
                {
                    "code": 0,
                    "data": {
                        "task_list1": [
                            {"code": "signin_c", "completeTimes": task_state["signin"], "limitTimes": 1},
                            {"code": "browse_post_c", "completeTimes": task_state["browse"], "limitTimes": 5},
                            {"code": "like_post_c", "completeTimes": task_state["like"], "limitTimes": 5},
                            {"code": "share", "completeTimes": task_state["share"], "limitTimes": 1},
                        ]
                    },
                }
            )
        if path == "/apihub/api/signin":
            task_state["signin"] = 1
            return _json({"code": 0, "data": {"goldCoin": 10}})
        if path == "/bbs/api/getRecommendPostList":
            return _json(
                {
                    "code": 0,
                    "data": {
                        "list": [
                            {
                                "postId": f"tp{i}",
                                "selfOperation": {"liked": False},
                            }
                            for i in range(1, 13)
                        ]
                    },
                }
            )
        if path == "/bbs/api/getPostFull":
            assert request.url.params.get("postId")
            task_state["browse"] += 1
            return _json({"code": 0, "data": {"post": {"selfOperation": {"liked": False}}}})
        if path == "/bbs/api/post/like":
            task_state["like"] += 1
            return _json({"code": 0, "data": None})
        if path == "/bbs/api/post/share":
            task_state["share"] += 1
            return _json({"code": 0, "data": None})
        if path == "/apihub/api/getUserCoinTaskState":
            return _json({"code": 0, "data": {"todayCoin": 150, "limitCoin": 150}})
        raise AssertionError(f"unexpected request {request.method} {request.url}")

    provider = tg.TaygedoProvider(
        transport=httpx.MockTransport(handler), sleep=_noop_sleep
    )
    account = sf.accounts.AccountRecord(
        uid="acc-tg-coin",
        name="塔吉多账号",
        TaygedoToken=_taygedo_token(),
        game_switches={
            "taygedo:1256": False,
            "taygedo:1289": False,
            "taygedo:cloud": False,
        },
    )
    ctx = _ctx(sf, "taygedo", account)
    ctx.taygedo_coin_enabled = True
    outcome = asyncio.run(provider.sign(ctx))
    rows = {row.name: row for row in outcome.results}
    assert set(rows) == {"塔塔币获取"}
    coin = rows["塔塔币获取"]
    assert coin.status == sf.state.RESULT_SUCCESS
    assert coin.reward == "今日塔塔币 150/150"
    assert coin.optional is True
    assert task_state == {"signin": 1, "browse": 5, "like": 5, "share": 1}


def test_taygedo_access_token_402_refreshes(sf):
    tg = sf.taygedo
    seen: list[httpx.Request] = []
    updates: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        path = request.url.path
        if path == "/apihub/api/getGameRecordCard":
            return _json({"code": 0, "data": []})
        if path == "/usercenter/api/v2/getGameRoles":
            return httpx.Response(402)
        if path == "/usercenter/api/refreshToken":
            assert request.headers.get("authorization") == "ref-token"
            return _json(
                {
                    "code": 0,
                    "data": {
                        "accessToken": "acc-new",
                        "refreshToken": "ref-new",
                        "uid": "10001",
                    },
                }
            )
        raise AssertionError(f"unexpected request {request.method} {request.url}")

    provider = tg.TaygedoProvider(transport=httpx.MockTransport(handler), sleep=_noop_sleep)
    account = sf.accounts.AccountRecord(
        uid="acc-tg-402",
        name="塔吉多账号",
        TaygedoToken=_taygedo_token(),
    )
    ctx = _ctx(sf, "taygedo", account)
    ctx.update_token = lambda field, value: updates.append((field, value))
    outcome = asyncio.run(provider.sign(ctx))
    rows = outcome.results
    assert len(rows) == 1
    assert rows[0].key == "taygedo:auth"
    assert rows[0].status == sf.state.RESULT_FAILED
    assert "已刷新" in rows[0].reason
    assert updates and updates[0][0] == "TaygedoToken"
    refreshed = json.loads(updates[0][1])
    assert refreshed["accessToken"] == "acc-new"
    assert refreshed["refreshToken"] == "ref-new"
    assert any(r.url.path == "/usercenter/api/refreshToken" for r in seen)


def test_taygedo_cloud_10004_auth_wording(sf):
    tg = sf.taygedo
    error = tg._api_error(
        "云异环时长",
        httpx.Response(200),
        {"code": 10004, "msg": "", "message": "登陆失效，需要重新登陆"},
    )
    assert isinstance(error, tg._AuthError)
    assert "鉴权失败" in str(error)


# ── 社区互动任务异常分支 ──────────────────────────────────────────────────────


def test_kuro_coin_progress_not_confirmed(sf):
    ku = sf.kuro

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/user/mineV2":
            return _json({"code": "200", "data": {"mine": {"userId": "9003"}}})
        if path == "/user/signIn":
            return _json({"code": "200", "data": {"gainVoList": [{"gainTyp": "2", "gainValue": "10"}]}})
        if path == "/encourage/level/getTaskProcess":
            return _json(
                {
                    "code": "200",
                    "data": {
                        "dailyTask": [
                            {"remark": "用户签到", "needActionTimes": 1, "completeTimes": 1},
                            {"remark": "浏览3篇帖子", "needActionTimes": 3, "completeTimes": 2},
                            {"remark": "点赞5次", "needActionTimes": 5, "completeTimes": 5},
                            {"remark": "分享1次帖子", "needActionTimes": 1, "completeTimes": 1},
                        ]
                    },
                }
            )
        if path == "/forum/list":
            return _json(
                {"code": "200", "data": {"postList": [{"postId": "p1", "userId": "u1", "isLike": False}]}}
            )
        if path == "/forum/getPostDetail":
            return _json({"code": "200", "data": {}})
        if path == "/encourage/gold/getTotalGold":
            return _json({"code": "200", "data": {"goldNum": 120}})
        raise AssertionError(f"unexpected request {request.method} {request.url}")

    provider = ku.KuroProvider(transport=httpx.MockTransport(handler), sleep=_noop_sleep)
    account = sf.accounts.AccountRecord(
        uid="acc-kuro-progress",
        name="库街区账号",
        KuroToken="kuro-jwt",
        game_switches={"kuro:2": False, "kuro:3": False},
    )
    ctx = _ctx(sf, "kuro", account)
    ctx.kuro_coin_enabled = True
    outcome = asyncio.run(provider.sign(ctx))
    rows = {row.name: row for row in outcome.results}
    coin = rows["库洛币获取"]
    assert coin.status == sf.state.RESULT_FAILED
    assert coin.optional is True
    assert "未被服务确认" in coin.reason
    assert coin.reward == "库洛币 120"


def test_kuro_coin_522_skips_and_posts_exhausted(sf):
    ku = sf.kuro
    pages: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/user/mineV2":
            return _json({"code": "200", "data": {"mine": {"userId": "9004"}}})
        if path == "/user/signIn":
            return _json({"code": "200", "data": {"gainVoList": [{"gainTyp": "2", "gainValue": "10"}]}})
        if path == "/encourage/level/getTaskProcess":
            return _json(
                {
                    "code": "200",
                    "data": {
                        "dailyTask": [
                            {"remark": "用户签到", "needActionTimes": 1, "completeTimes": 1},
                            {"remark": "浏览3篇帖子", "needActionTimes": 3, "completeTimes": 2},
                            {"remark": "点赞5次", "needActionTimes": 5, "completeTimes": 5},
                            {"remark": "分享1次帖子", "needActionTimes": 1, "completeTimes": 1},
                        ]
                    },
                }
            )
        if path == "/forum/list":
            form = parse_qs(request.content.decode("utf-8"))
            page = form["pageIndex"][0]
            pages.append(page)
            return _json(
                {"code": "200", "data": {"postList": [{"postId": f"p{page}", "userId": "u1", "isLike": False}]}}
            )
        if path == "/forum/getPostDetail":
            return _json({"code": "522", "msg": "任务已完成"})
        if path == "/encourage/gold/getTotalGold":
            return _json({"code": "200", "data": {"goldNum": 50}})
        raise AssertionError(f"unexpected request {request.method} {request.url}")

    provider = ku.KuroProvider(transport=httpx.MockTransport(handler), sleep=_noop_sleep)
    account = sf.accounts.AccountRecord(
        uid="acc-kuro-522",
        name="库街区账号",
        KuroToken="kuro-jwt",
        game_switches={"kuro:2": False, "kuro:3": False},
    )
    ctx = _ctx(sf, "kuro", account)
    ctx.kuro_coin_enabled = True
    outcome = asyncio.run(provider.sign(ctx))
    rows = {row.name: row for row in outcome.results}
    coin = rows["库洛币获取"]
    assert coin.status == sf.state.RESULT_FAILED
    assert "帖子列表已用尽" in coin.reason
    assert coin.reward == "库洛币 50"
    assert pages == ["1", "2", "3"]


def test_kuro_coin_risk_and_gold_auth_errors(sf):
    ku = sf.kuro

    def make_handler(gold_response):
        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if path == "/user/mineV2":
                return _json({"code": "200", "data": {"mine": {"userId": "9005"}}})
            if path == "/user/signIn":
                return _json({"code": "200", "data": {"gainVoList": [{"gainTyp": "2", "gainValue": "10"}]}})
            if path == "/encourage/level/getTaskProcess":
                if gold_response == "progress_risk":
                    return _json({"code": "220", "msg": "请求过于频繁，请稍后再试"})
                return _json(
                    {
                        "code": "200",
                        "data": {
                            "dailyTask": [
                                {"remark": "用户签到", "needActionTimes": 1, "completeTimes": 1},
                                {"remark": "浏览3篇帖子", "needActionTimes": 3, "completeTimes": 3},
                                {"remark": "点赞5次", "needActionTimes": 5, "completeTimes": 5},
                                {"remark": "分享1次帖子", "needActionTimes": 1, "completeTimes": 1},
                            ]
                        },
                    }
                )
            if path == "/encourage/gold/getTotalGold":
                return gold_response()
            raise AssertionError(f"unexpected request {request.method} {request.url}")

        return handler

    def run(handler):
        provider = ku.KuroProvider(transport=httpx.MockTransport(handler), sleep=_noop_sleep)
        account = sf.accounts.AccountRecord(
            uid="acc-kuro-risk",
            name="库街区账号",
            KuroToken="kuro-jwt",
            game_switches={"kuro:2": False, "kuro:3": False},
        )
        ctx = _ctx(sf, "kuro", account)
        ctx.kuro_coin_enabled = True
        return asyncio.run(provider.sign(ctx))

    # 互动过程中遇到风控：结果为可选风控行，不抛出
    outcome = run(make_handler("progress_risk"))
    rows = {row.name: row for row in outcome.results}
    assert rows["库洛币获取"].status == sf.state.RESULT_RISK
    assert rows["库洛币获取"].optional is True
    assert "风控" in rows["库洛币获取"].reason

    # 查询余额时鉴权失效：向上抛 SignError(ERR_AUTH)
    with pytest.raises(sf.state.SignError) as exc_info:
        run(make_handler(lambda: httpx.Response(401)))
    assert exc_info.value.code == sf.state.ERR_AUTH

    # 查询余额时触发风控：转为可选 RESULT_RISK
    outcome = run(
        make_handler(lambda: _json({"code": "220", "msg": "请求过于频繁，请稍后再试"}))
    )
    rows = {row.name: row for row in outcome.results}
    assert rows["库洛币获取"].status == sf.state.RESULT_RISK
    assert rows["库洛币获取"].optional is True
    assert "风控" in rows["库洛币获取"].reason


def test_taygedo_coin_state_auth_error_raises(sf):
    tg = sf.taygedo

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/apihub/api/getGameRecordCard":
            return _json({"code": 0, "data": []})
        if path == "/usercenter/api/v2/getGameRoles":
            return _json({"code": 0, "data": []})
        if path == "/apihub/api/getUserTasks":
            return _json(
                {
                    "code": 0,
                    "data": {
                        "task_list1": [
                            {"code": "signin_c", "completeTimes": 1, "limitTimes": 1},
                            {"code": "browse_post_c", "completeTimes": 5, "limitTimes": 5},
                            {"code": "like_post_c", "completeTimes": 5, "limitTimes": 5},
                            {"code": "share", "completeTimes": 1, "limitTimes": 1},
                        ]
                    },
                }
            )
        if path == "/apihub/api/getUserCoinTaskState":
            return _json({"code": 10004, "msg": "", "message": "登陆失效，需要重新登陆"})
        raise AssertionError(f"unexpected request {request.method} {request.url}")

    provider = tg.TaygedoProvider(transport=httpx.MockTransport(handler), sleep=_noop_sleep)
    token = json.dumps(
        {"accessToken": "acc", "refreshToken": "", "uid": "10001", "deviceId": "dev-1"},
        separators=(",", ":"),
    )
    account = sf.accounts.AccountRecord(
        uid="acc-tg-coin-auth",
        name="塔吉多账号",
        TaygedoToken=token,
        game_switches={"taygedo:1256": False, "taygedo:1289": False, "taygedo:cloud": False},
    )
    ctx = _ctx(sf, "taygedo", account)
    ctx.taygedo_coin_enabled = True
    with pytest.raises(sf.state.SignError) as exc_info:
        asyncio.run(provider.sign(ctx))
    assert exc_info.value.code == sf.state.ERR_AUTH


def test_taygedo_coin_state_risk_returns_optional_risk(sf):
    tg = sf.taygedo

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/apihub/api/getGameRecordCard":
            return _json({"code": 0, "data": []})
        if path == "/usercenter/api/v2/getGameRoles":
            return _json({"code": 0, "data": []})
        if path == "/apihub/api/getUserTasks":
            return _json(
                {
                    "code": 0,
                    "data": {
                        "task_list1": [
                            {"code": "signin_c", "completeTimes": 1, "limitTimes": 1},
                            {"code": "browse_post_c", "completeTimes": 5, "limitTimes": 5},
                            {"code": "like_post_c", "completeTimes": 5, "limitTimes": 5},
                            {"code": "share", "completeTimes": 1, "limitTimes": 1},
                        ]
                    },
                }
            )
        if path == "/apihub/api/getUserCoinTaskState":
            return _json({"code": 1, "msg": "触发风控，请稍后再试"})
        raise AssertionError(f"unexpected request {request.method} {request.url}")

    provider = tg.TaygedoProvider(transport=httpx.MockTransport(handler), sleep=_noop_sleep)
    token = json.dumps(
        {"accessToken": "acc", "refreshToken": "ref", "uid": "10001", "deviceId": "dev-1"},
        separators=(",", ":"),
    )
    account = sf.accounts.AccountRecord(
        uid="acc-tg-coin-risk",
        name="塔吉多账号",
        TaygedoToken=token,
        game_switches={"taygedo:1256": False, "taygedo:1289": False, "taygedo:cloud": False},
    )
    ctx = _ctx(sf, "taygedo", account)
    ctx.taygedo_coin_enabled = True
    outcome = asyncio.run(provider.sign(ctx))
    rows = {row.name: row for row in outcome.results}
    assert "塔塔币获取" in rows
    assert rows["塔塔币获取"].status == sf.state.RESULT_RISK
    assert rows["塔塔币获取"].optional is True
    assert "风控" in rows["塔塔币获取"].reason


def test_taygedo_coin_rate_limit_returns_optional_failed(sf):
    tg = sf.taygedo

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/apihub/api/getGameRecordCard":
            return _json({"code": 0, "data": []})
        if path == "/usercenter/api/v2/getGameRoles":
            return _json({"code": 0, "data": []})
        if path == "/apihub/api/getUserTasks":
            return _json(
                {
                    "code": 0,
                    "data": {
                        "task_list1": [
                            {"code": "signin_c", "completeTimes": 1, "limitTimes": 1},
                            {"code": "browse_post_c", "completeTimes": 5, "limitTimes": 5},
                            {"code": "like_post_c", "completeTimes": 5, "limitTimes": 5},
                            {"code": "share", "completeTimes": 1, "limitTimes": 1},
                        ]
                    },
                }
            )
        if path == "/apihub/api/getUserCoinTaskState":
            return _json({"code": 429, "msg": "请求过于频繁，请稍后再试"})
        raise AssertionError(f"unexpected request {request.method} {request.url}")

    provider = tg.TaygedoProvider(transport=httpx.MockTransport(handler), sleep=_noop_sleep)
    token = json.dumps(
        {"accessToken": "acc", "refreshToken": "ref", "uid": "10001", "deviceId": "dev-1"},
        separators=(",", ":"),
    )
    account = sf.accounts.AccountRecord(
        uid="acc-tg-coin-rate-limit",
        name="塔吉多账号",
        TaygedoToken=token,
        game_switches={"taygedo:1256": False, "taygedo:1289": False, "taygedo:cloud": False},
    )
    ctx = _ctx(sf, "taygedo", account)
    ctx.taygedo_coin_enabled = True
    outcome = asyncio.run(provider.sign(ctx))
    rows = {row.name: row for row in outcome.results}
    assert rows["塔塔币获取"].status == sf.state.RESULT_FAILED
    assert rows["塔塔币获取"].optional is True
    assert "限流" in rows["塔塔币获取"].reason