"""米游社 Provider 协议测试：Cookie 解析、DS 签名、MockTransport 全流程。"""

from __future__ import annotations

import hashlib
import importlib
import importlib.util
import json
import sys
import types
import uuid
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

SRC_DIR = Path(__file__).resolve().parents[1] / "src" / "bettermas" / "signflow"


@pytest.fixture(scope="module")
def sfmys():
    package_name = "_bettermas_signflow_mys_testpkg"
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
    modules.state = importlib.import_module(f"{package_name}.state")
    modules.engine = importlib.import_module(f"{package_name}.engine")
    modules.accounts = importlib.import_module(f"{package_name}.accounts")
    modules.providers = importlib.import_module(f"{package_name}.providers")
    modules.common = importlib.import_module(f"{package_name}.providers._common")
    modules.service = importlib.import_module(f"{package_name}.service")
    modules.miyoushe = importlib.import_module(f"{package_name}.providers.miyoushe")
    yield modules
    for name in [n for n in list(sys.modules) if n.startswith(package_name)]:
        sys.modules.pop(name, None)


def _noop_sleep(_seconds):
    async def _inner():
        return None

    return _inner()


def _json(payload, status=200, headers=None):
    return httpx.Response(status, json=payload, headers=headers or {})


def _account(sfmys, token: str, **kwargs):
    return sfmys.accounts.AccountRecord(
        uid=kwargs.pop("uid", "acct-1"),
        name=kwargs.pop("name", "墨巧云"),
        MiyousheToken=token,
        **kwargs,
    )


def _ctx(sfmys, account, updates=None, blocked=None):
    updates = updates if updates is not None else []
    blocked = blocked if blocked is not None else []
    target = sfmys.state.Target(
        id=f"{account.uid}:miyoushe",
        name=account.name,
        provider="miyoushe",
        account_uid=account.uid,
        account_name=account.name,
    )
    return sfmys.providers.ProviderContext(
        provider="miyoushe",
        account=account,
        target=target,
        update_token=lambda field, value: updates.append((field, value)),
        mark_coin_blocked=lambda day: blocked.append(day),
    )


def test_miyoushe_helpers_cookie_and_ds(sfmys):
    mys = sfmys.miyoushe
    token = (
        "cookie_token_v2=ct2; stoken_v2=v2_token; mid_v2=mid2; "
        "ltuid_v2=10001; foo=bar"
    )
    session = mys.build_session(token)
    assert session.uid == "10001"
    assert session.cookie_token == "ct2"
    assert session.stoken == "v2_token"
    assert session.mid == "mid2"
    assert session.cookies["stuid"] == "10001"
    assert session.has_stoken_v2 is True
    assert session.device_id == str(uuid.uuid3(uuid.NAMESPACE_URL, "10001"))

    # DS 签名：确定性输入 -> 可复算
    stamp = 1700000000
    nonce = "abc123"
    web_raw = f"salt={mys.SALT_WEB}&t={stamp}&r={nonce}"
    expected_web = f"{stamp},{nonce},{hashlib.md5(web_raw.encode()).hexdigest()}"
    assert mys.generate_ds(timestamp=stamp, nonce=nonce) == expected_web

    body = '{"act_id":"x"}'
    data_raw = f"salt={mys.SALT_DATA}&t={stamp}&r={nonce}&b={body}&q="
    expected_data = f"{stamp},{nonce},{hashlib.md5(data_raw.encode()).hexdigest()}"
    assert mys.generate_ds(body=body, timestamp=stamp, nonce=nonce) == expected_data

    merged = mys.merge_cookie_update("cookie_token=old; stuid=1; keep=yes", "cookie_token=new")
    cookies = mys.parse_cookie(merged)
    assert cookies["cookie_token"] == "new"
    assert cookies["stuid"] == "1"
    assert cookies["keep"] == "yes"


def test_miyoushe_full_sign_flow_and_coin(sfmys):
    mys = sfmys.miyoushe
    requests: list[httpx.Request] = []
    state_calls = {"count": 0}
    sign_in_gids: list[str] = []
    signed_games: set[str] = set()

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        parsed = urlparse(str(request.url))
        path = parsed.path
        query = parse_qs(parsed.query)
        if path == "/binding/api/getUserGameRolesByCookie":
            assert request.headers.get("DS")
            assert "cookie_token=ct" in request.headers.get("Cookie", "")
            return _json(
                {
                    "retcode": 0,
                    "message": "OK",
                    "data": {
                        "list": [
                            {
                                "game_biz": "hk4e_cn",
                                "region": "cn_gf01",
                                "game_uid": "1001",
                                "nickname": "墨巧云",
                                "is_chosen": True,
                            },
                            {
                                "game_biz": "hkrpg_cn",
                                "region": "prod_gf_cn",
                                "game_uid": "2002",
                                "nickname": "無名",
                            },
                            {
                                "game_biz": "nap_cn",
                                "region": "prod_gf_cn",
                                "game_uid": "3003",
                                "nickname": "墨巧云",
                            },
                            {
                                "game_biz": "unknown_game",
                                "region": "cn",
                                "game_uid": "9999",
                                "nickname": "x",
                            },
                        ]
                    },
                }
            )
        if path == "/event/luna/info":
            act_id = query.get("act_id", [""])[0]
            if act_id == mys.GAMES["hk4e_cn"].act_id:
                assert request.headers.get("x-rpc-signgame") == "hk4e"
                assert "DS" in request.headers
                return _json(
                    {
                        "retcode": 0,
                        "message": "OK",
                        "data": {"is_sign": True, "total_sign_day": 2},
                    }
                )
            if act_id == mys.GAMES["hkrpg_cn"].act_id:
                done = "hkrpg_cn" in signed_games
                return _json(
                    {
                        "retcode": 0,
                        "message": "OK",
                        "data": {
                            "is_sign": done,
                            "total_sign_day": 2 if done else 1,
                        },
                    }
                )
            return _json({"retcode": 0, "message": "OK", "data": {}})
        if path == "/event/luna/home":
            act_id = query.get("act_id", [""])[0]
            assert act_id == mys.GAMES["hk4e_cn"].act_id
            return _json(
                {
                    "retcode": 0,
                    "message": "OK",
                    "data": {
                        "awards": [
                            {"name": "原石", "cnt": 60},
                            {"name": "摩拉", "cnt": 10000},
                        ]
                    },
                }
            )
        if path == "/event/luna/sign":
            body = json.loads(request.content.decode())
            assert body["act_id"] == mys.GAMES["hkrpg_cn"].act_id
            assert body["uid"] == "2002"
            assert request.headers.get("Cookie")
            signed_games.add("hkrpg_cn")
            return _json(
                {
                    "retcode": 0,
                    "message": "OK",
                    "data": {"award": {"name": "星琼", "cnt": 20}},
                }
            )
        if path == "/apihub/wapi/getMissions":
            return _json(
                {
                    "retcode": 0,
                    "message": "OK",
                    "data": {
                        "missions": [
                            {"mission_key": "continuous_sign", "threshold": "3"}
                        ]
                    },
                }
            )
        if path == "/apihub/wapi/getUserMissionsState":
            state_calls["count"] += 1
            first = state_calls["count"] == 1
            return _json(
                {
                    "retcode": 0,
                    "message": "OK",
                    "data": {
                        "states": [
                            {
                                "mission_key": "continuous_sign",
                                "happened_times": "0" if first else "3",
                                "is_get_award": not first,
                            }
                        ],
                        "already_received_points": 10 if first else 30,
                    },
                }
            )
        if path == "/apihub/app/api/signIn":
            body = json.loads(request.content.decode())
            sign_in_gids.append(body["gids"])
            return _json({"retcode": 0, "message": "OK", "data": {}})
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    provider = mys.MiyousheProvider(
        transport=httpx.MockTransport(handler),
        delay_range=(0.0, 0.0),
        sleep=_noop_sleep,
    )
    account = _account(
        sfmys,
        "cookie_token=ct; stoken=v2_token; mid=mid1; stuid=10001",
        game_switches={"miyoushe:nap_cn": False},
    )
    updates: list[tuple[str, str]] = []
    outcome = __import__("asyncio").run(
        provider.sign(_ctx(sfmys, account, updates))
    )
    rows = outcome.results
    assert [row.name for row in rows] == ["原神", "崩坏：星穹铁道", "米游币签到"]
    assert rows[0].status == sfmys.state.RESULT_ALREADY
    assert rows[0].reward == "摩拉x10000"
    assert rows[1].status == sfmys.state.RESULT_SUCCESS
    assert rows[1].reward == "星琼x20"
    assert rows[2].status == sfmys.state.RESULT_SUCCESS
    assert rows[2].optional is True
    assert rows[2].reward == "新增 20 米游币"
    assert updates == []
    assert sign_in_gids == ["2", "5", "6"]
    # 绝区零被关闭，不应访问其 info/home/sign
    assert not any("zzz" in str(req.url) for req in requests)
    # 请求顺序：角色列表 -> 原神 info -> 原神 home -> 星穹铁道 info -> 星穹铁道 sign -> 星穹铁道复核 info
    assert [urlparse(str(r.url)).path for r in requests][:6] == [
        "/binding/api/getUserGameRolesByCookie",
        "/event/luna/info",
        "/event/luna/home",
        "/event/luna/info",
        "/event/luna/sign",
        "/event/luna/info",
    ]

    # 全部游戏关闭 -> 返回 skipped 结果；米游币签到开启时仍会独立执行
    closed = _account(
        sfmys,
        "cookie_token=ct; stoken=v2_token; mid=mid1; stuid=10001",
        game_switches={
            f"miyoushe:{gid}": False for gid in mys.GAME_ORDER
        },
    )
    requests.clear()
    skipped = __import__("asyncio").run(provider.sign(_ctx(sfmys, closed)))
    assert [row.name for row in skipped.results] == ["米游社", "米游币签到"]
    assert skipped.results[0].status == sfmys.state.RESULT_SKIPPED
    assert skipped.results[1].status == sfmys.state.RESULT_ALREADY
    assert skipped.results[1].optional is True
    assert [urlparse(str(r.url)).path for r in requests][:1] == [
        "/binding/api/getUserGameRolesByCookie"
    ]
    assert "/apihub/wapi/getMissions" in [
        urlparse(str(r.url)).path for r in requests
    ]
    assert not any("luna" in str(r.url) for r in requests)
    assert len(sign_in_gids) == 3


def test_miyoushe_initial_cookie_token_refresh(sfmys):
    mys = sfmys.miyoushe
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        parsed = urlparse(str(request.url))
        if parsed.path == "/auth/api/getCookieAccountInfoBySToken":
            assert "stoken=stoken123" in request.headers.get("Cookie", "")
            assert "mid=mid123" in request.headers.get("Cookie", "")
            return _json(
                {
                    "retcode": 0,
                    "message": "OK",
                    "data": {"cookie_token": "ct-new", "uid": "10001"},
                }
            )
        if parsed.path == "/binding/api/getUserGameRolesByCookie":
            assert "cookie_token=ct-new" in request.headers.get("Cookie", "")
            return _json({"retcode": 0, "message": "OK", "data": {"list": []}})
        raise AssertionError(f"unexpected request: {request.url}")

    provider = mys.MiyousheProvider(
        transport=httpx.MockTransport(handler),
        delay_range=(0.0, 0.0),
        sleep=_noop_sleep,
    )
    account = _account(sfmys, "stoken=stoken123; mid=mid123; stuid=10001")
    updates: list[tuple[str, str]] = []
    ctx = _ctx(sfmys, account, updates)
    ctx.coin_enabled = False
    outcome = __import__("asyncio").run(provider.sign(ctx))
    assert outcome.results[0].status == sfmys.state.RESULT_SKIPPED
    assert outcome.results[0].reason == "未找到米游社绑定的游戏角色"
    assert len(outcome.results) == 1
    assert len(updates) == 1
    field, value = updates[0]
    assert field == "MiyousheToken"
    cookies = mys.parse_cookie(value)
    assert cookies["cookie_token"] == "ct-new"
    assert cookies["stoken"] == "stoken123"
    assert cookies["mid"] == "mid123"
    assert cookies["stuid"] == "10001"
    assert account.MiyousheToken == value


def test_miyoushe_game_sign_refreshes_on_expired_session(sfmys):
    mys = sfmys.miyoushe
    requests: list[httpx.Request] = []
    sign_calls = {"count": 0}
    signed = {"done": False}

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        parsed = urlparse(str(request.url))
        if parsed.path == "/binding/api/getUserGameRolesByCookie":
            return _json(
                {
                    "retcode": 0,
                    "message": "OK",
                    "data": {
                        "list": [
                            {
                                "game_biz": "hkrpg_cn",
                                "region": "prod_gf_cn",
                                "game_uid": "2002",
                                "nickname": "無名",
                            }
                        ]
                    },
                }
            )
        if parsed.path == "/event/luna/info":
            return _json(
                {
                    "retcode": 0,
                    "message": "OK",
                    "data": {
                        "is_sign": signed["done"],
                        "total_sign_day": 2 if signed["done"] else 1,
                    },
                }
            )
        if parsed.path == "/event/luna/sign":
            sign_calls["count"] += 1
            if sign_calls["count"] == 1:
                return _json({"retcode": -100, "message": "登录失效，请重新登录"})
            assert "cookie_token=ct-refreshed" in request.headers.get("Cookie", "")
            signed["done"] = True
            return _json(
                {
                    "retcode": 0,
                    "message": "OK",
                    "data": {"award": {"name": "星琼", "cnt": 20}},
                }
            )
        if parsed.path == "/auth/api/getCookieAccountInfoBySToken":
            return _json(
                {
                    "retcode": 0,
                    "message": "OK",
                    "data": {"cookie_token": "ct-refreshed", "uid": "10001"},
                }
            )
        raise AssertionError(f"unexpected request: {request.url}")

    provider = mys.MiyousheProvider(
        transport=httpx.MockTransport(handler),
        delay_range=(0.0, 0.0),
        sleep=_noop_sleep,
    )
    # 含 stoken，可刷新；把米游币标记为今日待验证以避免请求讨论区接口
    today = mys.datetime.now(mys.UTC8).strftime("%Y-%m-%d")
    account = _account(
        sfmys,
        "cookie_token=ct-old; stoken=stoken123; mid=mid1; stuid=10001",
        coin_blocked_on=today,
    )
    updates: list[tuple[str, str]] = []
    outcome = __import__("asyncio").run(
        provider.sign(_ctx(sfmys, account, updates))
    )
    assert [row.name for row in outcome.results] == ["崩坏：星穹铁道", "米游币签到"]
    assert outcome.results[0].status == sfmys.state.RESULT_SUCCESS
    assert outcome.results[0].reward == "星琼x20"
    assert outcome.results[1].status == sfmys.state.RESULT_RISK
    assert outcome.results[1].optional is True
    assert sign_calls["count"] == 2
    assert len(updates) == 1
    assert "cookie_token=ct-refreshed" in updates[0][1]
    assert "stoken=stoken123" in updates[0][1]


def test_miyoushe_web_qr_fallback_overrides_old_cookie_token(sfmys):
    mys = sfmys.miyoushe
    info_calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        parsed = urlparse(str(request.url))
        if parsed.path == "/binding/api/getUserGameRolesByCookie":
            return _json(
                {
                    "retcode": 0,
                    "message": "OK",
                    "data": {
                        "list": [
                            {
                                "game_biz": "hk4e_cn",
                                "region": "cn_gf01",
                                "game_uid": "1001",
                                "nickname": "墨巧云",
                            }
                        ]
                    },
                }
            )
        if parsed.path == "/event/luna/info":
            info_calls["count"] += 1
            if info_calls["count"] == 1:
                assert "cookie_token=ct-old" in request.headers.get("Cookie", "")
                return _json({"retcode": -100, "message": "请登录后重试（-100）"})
            cookie = request.headers.get("Cookie", "")
            assert "cookie_token=ct-new" in cookie
            assert "cookie_token=ct-old" not in cookie
            return _json(
                {
                    "retcode": 0,
                    "message": "OK",
                    "data": {"is_sign": True, "total_sign_day": 1},
                }
            )
        if parsed.path == "/event/luna/home":
            return _json(
                {
                    "retcode": 0,
                    "message": "OK",
                    "data": {"awards": [{"name": "原石", "cnt": 60}]},
                }
            )
        if parsed.path == "/auth/api/getCookieAccountInfoBySToken":
            return _json(
                {
                    "retcode": -1,
                    "message": "请使用最新版本产品/链接以获得更佳体验",
                }
            )
        if parsed.path == "/account/ma-cn-passport/web/createQRLogin":
            return _json(
                {
                    "retcode": 0,
                    "message": "OK",
                    "data": {"ticket": "tk-1"},
                }
            )
        if parsed.path in (
            "/account/ma-cn-passport/app/scanQRLogin",
            "/account/ma-cn-passport/app/confirmQRLogin",
        ):
            return _json({"retcode": 0, "message": "OK", "data": {}})
        if parsed.path == "/account/ma-cn-passport/web/queryQRLoginStatus":
            return httpx.Response(
                200,
                json={"retcode": 0, "message": "OK", "data": {"status": "Confirmed"}},
                headers=[
                    ("set-cookie", "cookie_token_v2=ct-new; Path=/; HttpOnly"),
                    ("set-cookie", "ltuid_v2=10001; Path=/; HttpOnly"),
                ],
            )
        raise AssertionError(f"unexpected request: {request.url}")

    provider = mys.MiyousheProvider(
        transport=httpx.MockTransport(handler),
        delay_range=(0.0, 0.0),
        sleep=_noop_sleep,
    )
    today = mys.datetime.now(mys.UTC8).strftime("%Y-%m-%d")
    account = _account(
        sfmys,
        "cookie_token=ct-old; stoken=stoken123; mid=mid1; stuid=10001",
        coin_blocked_on=today,
    )
    updates: list[tuple[str, str]] = []
    outcome = __import__("asyncio").run(
        provider.sign(_ctx(sfmys, account, updates))
    )
    assert outcome.results[0].name == "原神"
    assert outcome.results[0].status == sfmys.state.RESULT_ALREADY
    assert outcome.results[0].reward == "原石x60"
    assert info_calls["count"] == 2
    assert len(updates) == 1
    saved = mys.parse_cookie(updates[0][1])
    assert saved["cookie_token"] == "ct-new"
    assert saved["cookie_token_v2"] == "ct-new"


def test_miyoushe_risk_control_and_coin_block(sfmys):
    mys = sfmys.miyoushe

    def forbidden(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, text="forbidden")

    provider = mys.MiyousheProvider(
        transport=httpx.MockTransport(forbidden),
        delay_range=(0.0, 0.0),
        sleep=_noop_sleep,
    )
    account = _account(sfmys, "cookie_token=ct; stoken=v2_token; mid=mid1; stuid=10001")
    with pytest.raises(sfmys.state.SignError) as excinfo:
        __import__("asyncio").run(provider.sign(_ctx(sfmys, account)))
    assert excinfo.value.code == sfmys.state.ERR_CAPTCHA
    assert excinfo.value.retryable is True

    blocked: list[str] = []
    sign_calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        parsed = urlparse(str(request.url))
        if parsed.path == "/binding/api/getUserGameRolesByCookie":
            return _json(
                {
                    "retcode": 0,
                    "message": "OK",
                    "data": {
                        "list": [
                            {
                                "game_biz": "hk4e_cn",
                                "region": "cn_gf01",
                                "game_uid": "1001",
                                "nickname": "墨巧云",
                            }
                        ]
                    },
                }
            )
        if parsed.path == "/event/luna/info":
            return _json(
                {
                    "retcode": 0,
                    "message": "OK",
                    "data": {"is_sign": True, "total_sign_day": 1},
                }
            )
        if parsed.path == "/event/luna/home":
            return _json(
                {
                    "retcode": 0,
                    "message": "OK",
                    "data": {"awards": [{"name": "原石", "cnt": 60}]},
                }
            )
        if parsed.path == "/apihub/wapi/getMissions":
            return _json(
                {
                    "retcode": 0,
                    "message": "OK",
                    "data": {
                        "missions": [
                            {"mission_key": "continuous_sign", "threshold": "3"}
                        ]
                    },
                }
            )
        if parsed.path == "/apihub/wapi/getUserMissionsState":
            sign_calls["count"] += 1
            return _json(
                {
                    "retcode": 0,
                    "message": "OK",
                    "data": {
                        "states": [
                            {
                                "mission_key": "continuous_sign",
                                "happened_times": "0",
                                "is_get_award": False,
                            }
                        ],
                        "already_received_points": 10,
                    },
                }
            )
        if parsed.path == "/apihub/app/api/signIn":
            return _json({"retcode": 1034, "message": "请先完成验证"})
        raise AssertionError(f"unexpected request: {request.url}")

    provider = mys.MiyousheProvider(
        transport=httpx.MockTransport(handler),
        delay_range=(0.0, 0.0),
        sleep=_noop_sleep,
    )
    account = _account(sfmys, "cookie_token=ct; stoken=v2_token; mid=mid1; stuid=10001")
    outcome = __import__("asyncio").run(
        provider.sign(_ctx(sfmys, account, [], blocked))
    )
    rows = outcome.results
    assert [row.name for row in rows] == ["原神", "米游币签到"]
    assert rows[0].status == sfmys.state.RESULT_ALREADY
    assert rows[1].status == sfmys.state.RESULT_RISK
    assert rows[1].optional is True
    assert blocked and len(blocked[0]) == 10 and blocked[0][4] == "-"
    assert account.coin_blocked_on == blocked[0]
    # 已记录今日待验证：下一次直接返回 risk，不再请求接口
    sign_calls["count"] = 0
    again = __import__("asyncio").run(
        provider.sign(_ctx(sfmys, account, [], blocked))
    )
    assert again.results[-1].status == sfmys.state.RESULT_RISK
    assert sign_calls["count"] == 0


def test_service_builtin_provider_metadata_and_account_options(sfmys, tmp_path):
    settings = sfmys.engine.SignFlowSettings(
        enabled=True,
        daily_time="08:00",
        reset_hour=4,
        max_attempts=3,
        notify=False,
    )
    service = sfmys.service.SignFlowService(
        tmp_path / "data" / "bettermas" / "signflow",
        codec=sfmys.accounts.PlainCodec(),
        settings_provider=lambda: settings,
        host_config_provider=lambda: None,
        signflow_accounts_file=tmp_path / "missing.json",
        legacy_config_dir=None,
    )
    names = service.register_builtin_providers()
    assert names == ["miyoushe", "skland", "kuro", "taygedo", "cloud_genshin", "cloud_starrail"]

    account = service.save_account(
        {
            "uid": "u-1",
            "name": "墨巧云",
            "gameSwitches": {"miyoushe:hk4e_cn": False},
            "tokens": {"MiyousheToken": "cookie_token=ct; stuid=1"},
        }
    )
    assert account["gameSwitches"]["miyoushe:hk4e_cn"] is False

    async def scenario():
        snap = await service.snapshot()
        assert sorted(snap["providers"]) == ["cloud_genshin", "cloud_starrail", "kuro", "miyoushe", "skland", "taygedo"]
        assert snap["providerLabels"]["miyoushe"] == "米游社"
        options = {(item["key"], item["name"]) for item in snap["gameOptions"]}
        assert ("miyoushe:hk4e_cn", "原神") in options
        assert ("miyoushe:hkrpg_cn", "崩坏：星穹铁道") in options
        assert ("miyoushe:nap_cn", "绝区零") in options
        assert any(key.startswith("skland:") for key, _ in options)
        assert any(key.startswith("kuro:") for key, _ in options)
        assert any(key.startswith("taygedo:") for key, _ in options)
        assert any(key.startswith("cloud_genshin:") for key, _ in options)
        assert ("cloud_starrail:starrail", "崩坏：星穹铁道·云游戏") in options
        assert snap["providerLabels"]["cloud_starrail"] == "云·星穹铁道"
        assert snap["targets"][0]["name"] == "墨巧云"
        assert snap["targets"][0]["provider"] == "miyoushe"
        assert snap["targets"][0]["providerLabel"] == "米游社"

    __import__("asyncio").run(scenario())

    # clearCoinBlocked 可清除待验证标记
    account_two = service.save_account(
        {
            "uid": "u-2",
            "name": "待验证",
            "enabled": False,
            "tokens": {"MiyousheToken": "cookie_token=ct; stuid=2"},
        }
    )
    assert account_two["coinBlockedOn"] == ""
    service._accounts.get("u-2").coin_blocked_on = "2026-12-22"
    cleared = service.save_account({"uid": "u-2", "clearCoinBlocked": True})
    assert cleared["coinBlockedOn"] == ""


def _proxy_authorization(client: httpx.AsyncClient) -> bytes | None:
    """读取代理 transport 的 pool 中实际携带的 Proxy-Authorization 头。"""
    for transport in client._mounts.values():
        pool = getattr(transport, "_pool", None)
        headers = dict(getattr(pool, "_proxy_headers", None) or [])
        if b"Proxy-Authorization" in headers:
            return headers[b"Proxy-Authorization"]
    return None


def test_resolve_proxy_passes_through_host_httpx_proxy(sfmys, monkeypatch):
    """宿主 Config.proxy 返回 httpx.Proxy 时应原样透传，而不是 str() 成 Proxy('...')。"""
    proxy = httpx.Proxy("http://user:pass@127.0.0.1:7890")
    host = types.ModuleType("auto_mas_core")
    host.Config = types.SimpleNamespace(proxy=proxy)
    monkeypatch.setitem(sys.modules, "auto_mas_core", host)

    assert sfmys.common.resolve_proxy() is proxy
    assert proxy.auth == ("user", "pass")

    provider = sfmys.miyoushe.MiyousheProvider()
    assert provider._resolve_proxy() is proxy

    expected_auth = b"Basic dXNlcjpwYXNz"  # base64("user:pass")

    async def scenario():
        async with sfmys.common.async_client() as client:
            assert isinstance(client, httpx.AsyncClient)
            assert _proxy_authorization(client) == expected_auth
        async with provider._client() as client:
            assert isinstance(client, httpx.AsyncClient)
            assert _proxy_authorization(client) == expected_auth

    __import__("asyncio").run(scenario())


def test_resolve_proxy_handles_string_empty_and_explicit_values(sfmys, monkeypatch):
    host = types.ModuleType("auto_mas_core")
    monkeypatch.setitem(sys.modules, "auto_mas_core", host)

    host.Config = types.SimpleNamespace(proxy="  http://127.0.0.1:7890  ")
    assert sfmys.common.resolve_proxy() == "http://127.0.0.1:7890"

    host.Config = types.SimpleNamespace(proxy=None)
    assert sfmys.common.resolve_proxy() is None

    host.Config = types.SimpleNamespace(proxy="")
    assert sfmys.common.resolve_proxy() is None

    assert sfmys.common.resolve_proxy("") is None
    assert sfmys.common.resolve_proxy("http://127.0.0.1:1080") == "http://127.0.0.1:1080"

    provider = sfmys.miyoushe.MiyousheProvider(proxy="http://127.0.0.1:1080")
    assert provider._resolve_proxy() == "http://127.0.0.1:1080"
    assert sfmys.miyoushe.MiyousheProvider(proxy="")._resolve_proxy() is None

    monkeypatch.setitem(sys.modules, "auto_mas_core", None)
    assert sfmys.common.resolve_proxy() is None


# ── 吸收蛋挞启动器（FufuLauncher）签到精华后的健壮性测试 ─────────────────────


def _role_payload(game_biz: str, game_uid: str, region: str = "cn_gf01") -> dict:
    return {
        "retcode": 0,
        "message": "OK",
        "data": {
            "list": [
                {
                    "game_biz": game_biz,
                    "region": region,
                    "game_uid": game_uid,
                    "nickname": "墨巧云",
                }
            ]
        },
    }


def test_miyoushe_rate_limit_retries_with_retry_after_and_backoff(sfmys):
    """HTTP 429 按 Retry-After 等待、-500004 指数退避重试，均不应误判为账号风控。"""

    mys = sfmys.miyoushe
    sleeps: list[float] = []

    async def record_sleep(seconds):
        sleeps.append(float(seconds))

    state = {"info_calls": 0, "sign_calls": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        path = urlparse(str(request.url)).path
        if path == "/binding/api/getUserGameRolesByCookie":
            return _json(_role_payload("hk4e_cn", "1001"))
        if path == "/event/luna/info":
            state["info_calls"] += 1
            if state["info_calls"] == 1:
                return httpx.Response(
                    429,
                    headers={"Retry-After": "1"},
                    json={"retcode": -1, "message": "too many requests"},
                )
            done = state["info_calls"] >= 3
            return _json(
                {
                    "retcode": 0,
                    "message": "OK",
                    "data": {
                        "is_sign": done,
                        "total_sign_day": 2 if done else 1,
                    },
                }
            )
        if path == "/event/luna/sign":
            state["sign_calls"] += 1
            if state["sign_calls"] == 1:
                return _json({"retcode": -500004, "message": "请求过于频繁"})
            return _json({"retcode": 0, "message": "OK", "data": {}})
        if path == "/event/luna/home":
            return _json(
                {
                    "retcode": 0,
                    "message": "OK",
                    "data": {
                        "awards": [
                            {"name": "原石", "cnt": 60},
                            {"name": "摩拉", "cnt": 10000},
                        ]
                    },
                }
            )
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    provider = mys.MiyousheProvider(
        transport=httpx.MockTransport(handler),
        delay_range=(0.0, 0.0),
        sleep=record_sleep,
    )
    ctx = _ctx(sfmys, _account(sfmys, "cookie_token=ct; stoken=v2_token; mid=mid1; stuid=10001"))
    ctx.coin_enabled = False
    outcome = __import__("asyncio").run(provider.sign(ctx))
    rows = outcome.results
    assert [row.name for row in rows] == ["原神"]
    assert rows[0].status == sfmys.state.RESULT_SUCCESS
    assert rows[0].reward == "摩拉x10000"
    assert state["info_calls"] == 3  # 429 + 重试成功 + 签到后复核
    assert state["sign_calls"] == 2
    # 429 按 Retry-After=1s 等待；-500004 按 2/4 秒指数退避 + 0–0.5s 抖动
    assert any(0.99 <= seconds <= 1.0 for seconds in sleeps)
    assert any(1.99 <= seconds <= 2.5 for seconds in sleeps)
    # 请求间节流：每次请求之间至少约 0.5s 间隔
    assert sleeps and all(seconds >= 0.4 for seconds in sleeps)


def test_miyoushe_rate_limit_exhausted_marks_role_failed(sfmys):
    mys = sfmys.miyoushe
    info_calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        path = urlparse(str(request.url)).path
        if path == "/binding/api/getUserGameRolesByCookie":
            return _json(_role_payload("hk4e_cn", "1001"))
        if path == "/event/luna/info":
            info_calls["count"] += 1
            return httpx.Response(
                429,
                headers={"Retry-After": "1"},
                json={"retcode": -1, "message": "too many requests"},
            )
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    provider = mys.MiyousheProvider(
        transport=httpx.MockTransport(handler),
        delay_range=(0.0, 0.0),
        sleep=_noop_sleep,
    )
    ctx = _ctx(sfmys, _account(sfmys, "cookie_token=ct; stoken=v2_token; mid=mid1; stuid=10001"))
    ctx.coin_enabled = False
    outcome = __import__("asyncio").run(provider.sign(ctx))
    rows = outcome.results
    assert [row.name for row in rows] == ["原神"]
    # 限流重试耗尽是普通可重试失败，不能标成风控（否则引擎会等次日验证码周期）
    assert rows[0].status == sfmys.state.RESULT_FAILED
    assert "限流" in rows[0].reason and "429" in rows[0].reason
    assert info_calls["count"] == 3  # 首次 + 最多 2 次重试


def test_miyoushe_role_discovery_rate_limit_exhausted_is_retryable_platform(sfmys):
    mys = sfmys.miyoushe
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        path = urlparse(str(request.url)).path
        if path == "/binding/api/getUserGameRolesByCookie":
            calls["count"] += 1
            return httpx.Response(
                429,
                headers={"Retry-After": "1"},
                json={"retcode": -1, "message": "too many requests"},
            )
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    provider = mys.MiyousheProvider(
        transport=httpx.MockTransport(handler),
        delay_range=(0.0, 0.0),
        sleep=_noop_sleep,
    )
    ctx = _ctx(sfmys, _account(sfmys, "cookie_token=ct; stoken=v2_token; mid=mid1; stuid=10001"))
    with pytest.raises(sfmys.state.SignError) as excinfo:
        __import__("asyncio").run(provider.sign(ctx))
    assert excinfo.value.code == sfmys.state.ERR_PLATFORM
    assert excinfo.value.retryable is True
    assert "限流" in str(excinfo.value) and "429" in str(excinfo.value)
    assert calls["count"] == 3


def test_miyoushe_sign_not_confirmed_is_failure(sfmys):
    """签到接口返回 retcode=0 但复核 is_sign 仍为 false 时，不能当作成功。"""

    mys = sfmys.miyoushe
    info_calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        path = urlparse(str(request.url)).path
        if path == "/binding/api/getUserGameRolesByCookie":
            return _json(_role_payload("hk4e_cn", "1001"))
        if path == "/event/luna/info":
            info_calls["count"] += 1
            return _json(
                {
                    "retcode": 0,
                    "message": "OK",
                    "data": {"is_sign": False, "total_sign_day": 1},
                }
            )
        if path == "/event/luna/sign":
            return _json({"retcode": 0, "message": "OK", "data": {"success": 0}})
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    provider = mys.MiyousheProvider(
        transport=httpx.MockTransport(handler),
        delay_range=(0.0, 0.0),
        sleep=_noop_sleep,
    )
    ctx = _ctx(sfmys, _account(sfmys, "cookie_token=ct; stoken=v2_token; mid=mid1; stuid=10001"))
    ctx.coin_enabled = False
    outcome = __import__("asyncio").run(provider.sign(ctx))
    rows = outcome.results
    assert rows[0].status == sfmys.state.RESULT_FAILED
    assert "复核" in rows[0].reason
    assert info_calls["count"] == 2


def test_miyoushe_first_bind_reports_actionable_failure(sfmys):
    mys = sfmys.miyoushe
    sign_calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        path = urlparse(str(request.url)).path
        if path == "/binding/api/getUserGameRolesByCookie":
            return _json(_role_payload("hk4e_cn", "1001"))
        if path == "/event/luna/info":
            return _json(
                {
                    "retcode": 0,
                    "message": "OK",
                    "data": {"is_sign": False, "first_bind": True, "total_sign_day": 0},
                }
            )
        if path == "/event/luna/sign":
            sign_calls["count"] += 1
            return _json({"retcode": 0, "message": "OK", "data": {}})
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    provider = mys.MiyousheProvider(
        transport=httpx.MockTransport(handler),
        delay_range=(0.0, 0.0),
        sleep=_noop_sleep,
    )
    ctx = _ctx(sfmys, _account(sfmys, "cookie_token=ct; stoken=v2_token; mid=mid1; stuid=10001"))
    ctx.coin_enabled = False
    outcome = __import__("asyncio").run(provider.sign(ctx))
    rows = outcome.results
    assert rows[0].status == sfmys.state.RESULT_FAILED
    assert "首次绑定" in rows[0].reason
    assert sign_calls["count"] == 0


def test_miyoushe_game_captcha_success_flag_marks_risk(sfmys):
    mys = sfmys.miyoushe
    info_calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        path = urlparse(str(request.url)).path
        if path == "/binding/api/getUserGameRolesByCookie":
            return _json(_role_payload("hk4e_cn", "1001"))
        if path == "/event/luna/info":
            info_calls["count"] += 1
            return _json(
                {
                    "retcode": 0,
                    "message": "OK",
                    "data": {"is_sign": False, "total_sign_day": 1},
                }
            )
        if path == "/event/luna/sign":
            return _json({"retcode": 0, "message": "OK", "data": {"success": 1}})
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    provider = mys.MiyousheProvider(
        transport=httpx.MockTransport(handler),
        delay_range=(0.0, 0.0),
        sleep=_noop_sleep,
    )
    ctx = _ctx(sfmys, _account(sfmys, "cookie_token=ct; stoken=v2_token; mid=mid1; stuid=10001"))
    ctx.coin_enabled = False
    outcome = __import__("asyncio").run(provider.sign(ctx))
    rows = outcome.results
    assert rows[0].status == sfmys.state.RESULT_RISK
    assert "安全验证" in rows[0].reason
    assert info_calls["count"] == 1


def test_miyoushe_webstatic_referer_for_bh3_and_refresh_once(sfmys):
    """崩坏3 使用 webstatic 活动页 Referer/Origin；一次运行内遇到多次登录失效只刷新一次。"""

    mys = sfmys.miyoushe
    seen: dict[str, str] = {}
    info_calls = {"count": 0}
    refresh_calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        path = urlparse(str(request.url)).path
        if path == "/binding/api/getUserGameRolesByCookie":
            return _json(_role_payload("bh3_cn", "5005", region="prod_gf_cn"))
        if path == "/event/luna/info":
            info_calls["count"] += 1
            seen.update({key.lower(): value for key, value in request.headers.items()})
            return _json({"retcode": -100, "message": "登录失效，请重新登录"})
        if path == "/auth/api/getCookieAccountInfoBySToken":
            refresh_calls["count"] += 1
            return _json(
                {
                    "retcode": 0,
                    "message": "OK",
                    "data": {"cookie_token": "ct-refreshed", "uid": "10001"},
                }
            )
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    provider = mys.MiyousheProvider(
        transport=httpx.MockTransport(handler),
        delay_range=(0.0, 0.0),
        sleep=_noop_sleep,
    )
    account = _account(
        sfmys,
        "cookie_token=ct-old; stoken=stoken123; mid=mid1; stuid=10001",
    )
    updates: list[tuple[str, str]] = []
    ctx = _ctx(sfmys, account, updates)
    ctx.coin_enabled = False
    with pytest.raises(sfmys.state.SignError) as excinfo:
        __import__("asyncio").run(provider.sign(ctx))
    assert excinfo.value.code == sfmys.state.ERR_AUTH
    assert info_calls["count"] == 2  # 首次 -100 -> 刷新后重试仍 -100 -> 不再重复刷新
    assert refresh_calls["count"] == 1
    assert updates and "cookie_token=ct-refreshed" in updates[0][1]
    assert seen["referer"].startswith("https://webstatic.mihoyo.com/bbs/event/signin/bh3/")
    assert seen["origin"] == "https://webstatic.mihoyo.com"
    assert "act.mihoyo.com" not in seen["referer"]


# ── 米游币讨论区（社区签到）：HTTP 429 是限流不是人机验证 ────────────────────


def _coin_flow_handler(sfmys, *, missions):
    """构造只跑米游币讨论区任务的 Mock 处理器，/getMissions 响应由 missions 控制。"""

    state = {"missions_calls": 0, "state_calls": 0, "sign_calls": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        path = urlparse(str(request.url)).path
        if path == "/binding/api/getUserGameRolesByCookie":
            return _json({"retcode": 0, "message": "OK", "data": {"list": []}})
        if path == "/apihub/wapi/getMissions":
            state["missions_calls"] += 1
            return missions(state["missions_calls"], request)
        if path == "/apihub/wapi/getUserMissionsState":
            state["state_calls"] += 1
            first = state["state_calls"] == 1
            return _json(
                {
                    "retcode": 0,
                    "message": "OK",
                    "data": {
                        "states": [
                            {
                                "mission_key": "continuous_sign",
                                "happened_times": "0" if first else "3",
                                "is_get_award": not first,
                            }
                        ],
                        "already_received_points": 10 if first else 30,
                    },
                }
            )
        if path == "/apihub/app/api/signIn":
            state["sign_calls"] += 1
            return _json({"retcode": 0, "message": "OK", "data": {}})
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    return handler, state


def _closed_games_account(sfmys):
    mys = sfmys.miyoushe
    return _account(
        sfmys,
        "cookie_token=ct; stoken=v2_token; mid=mid1; stuid=10001",
        game_switches={f"miyoushe:{gid}": False for gid in mys.GAME_ORDER},
    )


def test_miyoushe_bbs_rate_limit_retries_without_blocking_coin(sfmys):
    missions_ok = _json(
        {
            "retcode": 0,
            "message": "OK",
            "data": {
                "missions": [{"mission_key": "continuous_sign", "threshold": "3"}]
            },
        }
    )

    def missions(call: int, _request: httpx.Request) -> httpx.Response:
        if call == 1:
            return _json(
                {"retcode": -1, "message": "请求过于频繁"}, status=429, headers={"Retry-After": "1"}
            )
        return missions_ok

    handler, state = _coin_flow_handler(sfmys, missions=missions)
    waits: list[float] = []

    async def record_sleep(seconds):
        waits.append(float(seconds))

    provider = sfmys.miyoushe.MiyousheProvider(
        transport=httpx.MockTransport(handler),
        delay_range=(0.0, 0.0),
        sleep=record_sleep,
    )
    account = _closed_games_account(sfmys)
    blocked: list[str] = []
    outcome = __import__("asyncio").run(provider.sign(_ctx(sfmys, account, [], blocked)))
    coin = next(row for row in outcome.results if row.name == "米游币签到")
    assert coin.status == sfmys.state.RESULT_SUCCESS
    assert coin.reward == "新增 20 米游币"
    assert state["missions_calls"] == 2
    assert state["sign_calls"] == 3
    assert waits and waits[0] == 1.0  # 按 Retry-After=1s 等待后重试
    assert blocked == []
    assert not account.coin_blocked_on


def test_miyoushe_bbs_rate_limit_exhausted_is_failed_not_verification(sfmys):
    def missions(_call: int, _request: httpx.Request) -> httpx.Response:
        return _json(
            {"retcode": -1, "message": "请求过于频繁"}, status=429, headers={"Retry-After": "1"}
        )

    handler, state = _coin_flow_handler(sfmys, missions=missions)
    waits: list[float] = []

    async def record_sleep(seconds):
        waits.append(float(seconds))

    provider = sfmys.miyoushe.MiyousheProvider(
        transport=httpx.MockTransport(handler),
        delay_range=(0.0, 0.0),
        sleep=record_sleep,
    )
    account = _closed_games_account(sfmys)
    blocked: list[str] = []
    outcome = __import__("asyncio").run(provider.sign(_ctx(sfmys, account, [], blocked)))
    coin = next(row for row in outcome.results if row.name == "米游币签到")
    assert coin.status == sfmys.state.RESULT_FAILED
    assert "限流" in coin.reason and "429" in coin.reason
    assert state["missions_calls"] == 3  # 首次 + 2 次重试
    assert waits[:2] == [1.0, 1.0]
    assert blocked == []
    assert not account.coin_blocked_on


def test_miyoushe_bbs_long_retry_after_gives_up_without_waiting(sfmys):
    def missions(_call: int, _request: httpx.Request) -> httpx.Response:
        return _json(
            {"retcode": -1, "message": "请求过于频繁"}, status=429, headers={"Retry-After": "60"}
        )

    handler, state = _coin_flow_handler(sfmys, missions=missions)
    waits: list[float] = []

    async def record_sleep(seconds):
        waits.append(float(seconds))

    provider = sfmys.miyoushe.MiyousheProvider(
        transport=httpx.MockTransport(handler),
        delay_range=(0.0, 0.0),
        sleep=record_sleep,
    )
    account = _closed_games_account(sfmys)
    blocked: list[str] = []
    outcome = __import__("asyncio").run(provider.sign(_ctx(sfmys, account, [], blocked)))
    coin = next(row for row in outcome.results if row.name == "米游币签到")
    assert coin.status == sfmys.state.RESULT_FAILED
    assert "限流" in coin.reason
    assert state["missions_calls"] == 1
    assert waits == []
    assert blocked == []
    assert not account.coin_blocked_on


def test_miyoushe_bbs_aigis_header_marks_verification(sfmys):
    def missions(_call: int, _request: httpx.Request) -> httpx.Response:
        return _json(
            {"retcode": 0, "message": "OK", "data": {}},
            headers={"x-rpc-aigis": '{"session_id":"s1","data":"{}"}'},
        )

    handler, state = _coin_flow_handler(sfmys, missions=missions)
    provider = sfmys.miyoushe.MiyousheProvider(
        transport=httpx.MockTransport(handler),
        delay_range=(0.0, 0.0),
        sleep=_noop_sleep,
    )
    account = _closed_games_account(sfmys)
    blocked: list[str] = []
    outcome = __import__("asyncio").run(provider.sign(_ctx(sfmys, account, [], blocked)))
    coin = next(row for row in outcome.results if row.name == "米游币签到")
    assert coin.status == sfmys.state.RESULT_RISK
    assert blocked and account.coin_blocked_on == blocked[0]
    assert state["missions_calls"] == 1


def test_miyoushe_request_json_switches_ua_on_waf_page(sfmys):
    mys = sfmys.miyoushe
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(403, text="<html>blocked by waf</html>")
        return _json({"retcode": 0, "message": "OK", "data": {}})

    provider = mys.MiyousheProvider(
        transport=httpx.MockTransport(handler),
        delay_range=(0.0, 0.0),
        sleep=_noop_sleep,
    )

    async def run():
        async with provider._client() as client:
            return await provider._request_json(
                client,
                "GET",
                "https://api-takumi.mihoyo.com/event/luna/info",
                headers=mys.base_headers(),
            )

    payload, _ = __import__("asyncio").run(run())
    assert payload["retcode"] == 0
    assert len(calls) == 2
    assert calls[0].headers["user-agent"] == mys.APP_USER_AGENT
    assert calls[1].headers["user-agent"] == mys.APP_FALLBACK_USER_AGENT


def test_miyoushe_bbs_request_switches_ua_on_waf_page(sfmys):
    mys = sfmys.miyoushe
    seen_uas: list[str] = []
    ok = _json(
        {
            "retcode": 0,
            "message": "OK",
            "data": {
                "missions": [{"mission_key": "continuous_sign", "threshold": "3"}]
            },
        }
    )

    def missions(call: int, request: httpx.Request) -> httpx.Response:
        seen_uas.append(request.headers.get("user-agent", ""))
        if call == 1:
            return httpx.Response(403, text="<html>blocked by waf</html>")
        return ok

    handler, state = _coin_flow_handler(sfmys, missions=missions)
    provider = mys.MiyousheProvider(
        transport=httpx.MockTransport(handler),
        delay_range=(0.0, 0.0),
        sleep=_noop_sleep,
    )
    account = _closed_games_account(sfmys)
    blocked: list[str] = []
    outcome = __import__("asyncio").run(provider.sign(_ctx(sfmys, account, [], blocked)))
    coin = next(row for row in outcome.results if row.name == "米游币签到")
    assert coin.status == sfmys.state.RESULT_SUCCESS
    assert seen_uas[:2] == [mys.BBS_UA, mys.BBS_FALLBACK_UA]
    assert state["missions_calls"] == 2
    assert blocked == []
