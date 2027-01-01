"""签到登录协议单元测试：森空岛扫码、库街区/塔吉多短信、云游戏复用米游社凭据。

全部使用 httpx.MockTransport，不发起真实网络请求、不触发真实签到或短信。
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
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
    package_name = "_bettermas_signflow_login_testpkg"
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
    modules.skland = importlib.import_module(f"{package_name}.providers.skland")
    modules.miyoushe = importlib.import_module(f"{package_name}.providers.miyoushe")
    modules.common = importlib.import_module(f"{package_name}.providers._common")
    modules.kuro = importlib.import_module(f"{package_name}.providers.kuro")
    modules.taygedo = importlib.import_module(f"{package_name}.providers.taygedo")
    modules.cloud = importlib.import_module(f"{package_name}.providers.cloud_genshin")
    modules.cloud_sr = importlib.import_module(f"{package_name}.providers.cloud_starrail")
    modules.accounts = importlib.import_module(f"{package_name}.accounts")
    modules.providers = importlib.import_module(f"{package_name}.providers")
    modules.sms = importlib.import_module(f"{package_name}.sms")
    modules.qr = importlib.import_module(f"{package_name}.qr")
    modules.credentials = importlib.import_module(f"{package_name}.credentials")
    modules.state = importlib.import_module(f"{package_name}.state")
    yield modules
    for name in [n for n in list(sys.modules) if n.startswith(package_name)]:
        sys.modules.pop(name, None)


# ── 森空岛扫码 ────────────────────────────────────────────────────────────────


def test_skland_qr_create_without_did_and_status_parsing(sf):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("/gen_scan/login"):
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "scanId": "scan-123",
                        "scanUrl": "hypergryph://scan_login?scanId=scan-123",
                    },
                },
            )
        if request.url.path.endswith("/scan_status"):
            scan_id = request.url.params.get("scanId")
            if scan_id == "confirmed":
                return httpx.Response(
                    200,
                    text=json.dumps({"status": "0", "data": {"scanCode": "code-9"}}),
                    headers={"content-type": "text/plain"},
                )
            if scan_id == "scanned":
                return httpx.Response(
                    200,
                    text=json.dumps({"status": "1", "message": "已扫码，待确认"}),
                    headers={"content-type": "text/plain"},
                )
            return httpx.Response(
                200,
                text=json.dumps({"status": "1", "message": "未扫码"}),
                headers={"content-type": "text/plain"},
            )
        return httpx.Response(404)

    provider = sf.skland.SklandProvider(transport=httpx.MockTransport(handler))

    created = asyncio.run(provider.create_qr_login())
    assert created["ticket"] == "scan-123"
    assert created["qrUrl"].startswith("hypergryph://scan_login")
    assert created["device"]
    create_request = seen[0]
    assert create_request.headers.get("dId") in (None, "")
    assert create_request.content == b"{}"

    waiting = asyncio.run(provider.query_qr_login("scan-123"))
    assert waiting["status"] == "Init"
    assert "未扫码" in waiting["message"]

    scanned = asyncio.run(provider.query_qr_login("scanned"))
    assert scanned["status"] == "Scanned"

    confirmed = asyncio.run(provider.query_qr_login("confirmed"))
    assert confirmed == {"status": "Confirmed", "scanCode": "code-9", "message": ""}


# ── 库街区短信验证码登录 ──────────────────────────────────────────────────────


def test_kuro_sms_send_and_login(sf):
    seen: list[tuple[str, httpx.Request, dict[str, list[str]]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        form = parse_qs(request.content.decode("utf-8"), keep_blank_values=True)
        seen.append((request.url.path, request, form))
        if request.url.path.endswith("/user/getSmsCode"):
            return httpx.Response(200, json={"code": "200", "msg": "success", "data": None})
        if request.url.path.endswith("/user/sdkLogin"):
            return httpx.Response(
                200,
                json={
                    "code": "200",
                    "msg": "success",
                    "data": {"token": "kuro-jwt", "userId": 123456},
                },
            )
        return httpx.Response(404)

    provider = sf.kuro.KuroProvider(transport=httpx.MockTransport(handler))
    verification = {
        "lot_number": "lot-1",
        "pass_token": "pass-1",
        "gen_time": "1700000000",
        "captcha_output": "out-1",
    }
    # 缺少 captcha_id 时应直接拒绝，不发送请求
    with pytest.raises(ValueError):
        asyncio.run(
            provider.send_login_sms("13800138000", verification, "dev1", "dist1")
        )
    assert seen == []

    verification["captcha_id"] = sf.kuro.KURO_CAPTCHA_ID
    message = asyncio.run(
        provider.send_login_sms("13800138000", verification, "dev1", "dist1")
    )
    assert "发送" in message
    path, request, form = seen[-1]
    assert path.endswith("/user/getSmsCode")
    assert form["mobile"] == ["13800138000"]
    geetest = json.loads(form["geeTestData"][0])
    assert geetest["captcha_id"] == sf.kuro.KURO_CAPTCHA_ID
    assert geetest["lot_number"] == "lot-1"
    assert geetest["captcha_output"] == "out-1"
    assert request.headers.get("version") == "2.2.0"
    assert request.headers.get("devcode") == "dev1"
    assert request.headers.get("distinct_id") == "dist1"

    token = asyncio.run(
        provider.login_with_sms("13800138000", "654321", "dev1", "dist1")
    )
    credential = json.loads(token)
    assert credential == {
        "token": "kuro-jwt",
        "userId": "123456",
        "devCode": "dev1",
        "distinctId": "dist1",
    }
    path, request, form = seen[-1]
    assert path.endswith("/user/sdkLogin")
    assert form["mobile"] == ["13800138000"]
    assert form["code"] == ["654321"]
    assert form["devCode"] == ["dev1"]
    assert form["gameList"] == [""]


# ── 塔吉多短信验证码登录 ──────────────────────────────────────────────────────


def test_taygedo_sms_login_flow(sf):
    seen: list[tuple[str, httpx.Request, dict[str, list[str]]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        form = parse_qs(request.content.decode("utf-8"), keep_blank_values=True)
        seen.append((request.url.path, request, form))
        if request.url.path.endswith("/sendPhoneCaptchaWithOutLogin"):
            return httpx.Response(200, json={"code": 0, "message": "手机短信发送成功"})
        if request.url.path.endswith("/checkPhoneCaptchaWithOutLogin"):
            return httpx.Response(200, json={"code": 0, "message": "手机验证码正确"})
        if request.url.path.endswith("/openApi/sms/new/login"):
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "message": "登陆成功",
                    "result": {"token": "laohu-token", "userId": "8888"},
                },
            )
        if request.url.path.endswith("/usercenter/api/login"):
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "msg": "ok",
                    "data": {
                        "accessToken": "acc-token",
                        "refreshToken": "ref-token",
                        "uid": "10001",
                    },
                },
            )
        return httpx.Response(404)

    provider = sf.taygedo.TaygedoProvider(transport=httpx.MockTransport(handler))
    message = asyncio.run(provider.send_login_sms("13800138000", "device-a"))
    assert "发送" in message
    path, _, form = seen[-1]
    assert path.endswith("/sendPhoneCaptchaWithOutLogin")
    assert form["cellphone"] == ["13800138000"]
    assert form["deviceId"] == ["device-a"]
    assert form["sign"][0] == sf.taygedo._laohu_sms_sign(
        {k: v[0] for k, v in form.items() if k != "sign"}
    )

    token = asyncio.run(
        provider.login_with_sms("13800138000", "123456", "device-a")
    )
    credential = json.loads(token)
    assert credential["accessToken"] == "acc-token"
    assert credential["refreshToken"] == "ref-token"
    assert credential["uid"] == "10001"
    assert credential["deviceId"] == "device-a"
    assert credential["cloudToken"] == "laohu-token"
    assert credential["cloudUserId"] == "8888"

    login_paths = [item[0].rsplit("/", 1)[-1] for item in seen]
    assert "checkPhoneCaptchaWithOutLogin" in login_paths
    assert "login" in login_paths
    login_form = next(
        form for path, _, form in seen if path.endswith("/openApi/sms/new/login")
    )
    assert login_form["cellphone"][0] == sf.taygedo._aes_base64_encode("13800138000")
    assert login_form["captcha"][0] == sf.taygedo._aes_base64_encode("123456")
    user_center_request = next(
        request for path, request, _ in seen if path.endswith("/usercenter/api/login")
    )
    # 当前客户端协议：1.2.5 + ds + uid=0 + debug-uid=3 + deviceId（驼峰）
    assert user_center_request.headers.get("uid") == "0"
    assert user_center_request.headers.get("appVersion") == sf.taygedo.NATIVE_VERSION
    assert user_center_request.headers.get("debug-uid") == "3"
    assert user_center_request.headers.get("deviceId") == "device-a"
    assert user_center_request.headers.get("ds")


def test_taygedo_user_center_login_compat_fallback(sf):
    """当前协议返回 code=1 系统错误时，回退旧版 1.1.0 头重试一次。"""

    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if len(seen) == 1:
            return httpx.Response(200, json={"code": 1, "msg": "系统错误"})
        return httpx.Response(
            200,
            json={
                "code": 0,
                "msg": "ok",
                "data": {
                    "accessToken": "acc-2",
                    "refreshToken": "ref-2",
                    "uid": "10002",
                },
            },
        )

    provider = sf.taygedo.TaygedoProvider(transport=httpx.MockTransport(handler))

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await provider._user_center_login(
                client, "laohu", "8888", "device-b"
            )

    # 用同一 provider 的 MockTransport 会被 client 参数覆盖，这里直接让 handler 计数。
    result = asyncio.run(run())
    assert result == {
        "accessToken": "acc-2",
        "refreshToken": "ref-2",
        "uid": "10002",
    }
    assert len(seen) == 2
    assert seen[0].headers.get("appVersion") == sf.taygedo.NATIVE_VERSION
    assert seen[0].headers.get("ds")
    assert seen[1].headers.get("appversion") == "1.1.0"
    assert seen[1].headers.get("uid") == "10000000"


# ── 云原神复用米游社凭据 ──────────────────────────────────────────────────────


def test_cloud_genshin_reuses_miyoushe_credential(sf):
    account = sf.accounts.AccountRecord(
        uid="u1", MiyousheToken="cookie_token=abc; ltuid=42; ltuid_v2=42"
    )
    provider = sf.cloud.CloudGenshinProvider()
    targets = provider.build_targets(account)
    assert len(targets) == 1
    assert targets[0].provider == "cloud_genshin"
    assert provider.build_targets(sf.accounts.AccountRecord(uid="u2")) == []

    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "retcode": 0,
                "data": {"combo_token": "ct-1", "open_id": "open-9"},
            },
        )

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await provider._prepare_credential(client, account.MiyousheToken)

    credential, from_cookie = asyncio.run(run())
    assert from_cookie is True
    assert credential.startswith("ai=4;ci=1;oi=open-9;ct=ct-1;si=")
    assert seen[0].url == sf.cloud.WEB_LOGIN_URL
    assert "cookie_token=abc" in seen[0].headers.get("cookie", "")


# ── 云·星穹铁道复用米游社凭据 ────────────────────────────────────────────────


def test_cloud_starrail_reuses_miyoushe_credential(sf):
    account = sf.accounts.AccountRecord(
        uid="u1", MiyousheToken="cookie_token=abc; ltuid=42; ltuid_v2=42"
    )
    provider = sf.cloud_sr.CloudStarrailProvider()
    targets = provider.build_targets(account)
    assert len(targets) == 1
    assert targets[0].provider == "cloud_starrail"
    assert targets[0].id == "u1:cloud_starrail"
    assert provider.game_options == [
        {
            "id": "starrail",
            "name": "崩坏：星穹铁道·云游戏",
            "key": "cloud_starrail:starrail",
        }
    ]
    assert provider.build_targets(sf.accounts.AccountRecord(uid="u2")) == []

    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "retcode": 0,
                "data": {
                    "app_id": 8,
                    "channel_id": 1,
                    "combo_token": "ct-hsr",
                    "open_id": "open-8",
                },
            },
        )

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await provider._prepare_credential(client, account.MiyousheToken)

    credential, from_cookie = asyncio.run(run())
    assert from_cookie is True
    expected_sign = hmac.new(
        b"4650f3a396d34d576c3d65df26415394",
        b"app_id=8&channel_id=1&combo_token=ct-hsr&open_id=open-8",
        hashlib.sha256,
    ).hexdigest()
    assert credential == (
        f"ai=8;ci=1;oi=open-8;ct=ct-hsr;si={expected_sign};bi=hkrpg_cn"
    )
    assert seen[0].url == sf.cloud_sr.WEB_LOGIN_URL
    assert seen[0].headers.get("x-rpc-app_id") == "8"
    assert seen[0].headers.get("x-rpc-game_biz") == "hkrpg_cn"
    assert seen[0].headers.get("x-rpc-mdk_version") == "2.49.0"
    assert "cookie_token=abc" in seen[0].headers.get("cookie", "")
    assert json.loads(seen[0].content) == {"app_id": 8, "channel_id": 1}


def test_cloud_starrail_sign_flow_acks_notification_and_reports_gain(sf):
    account = sf.accounts.AccountRecord(
        uid="u2", name="开拓者", MiyousheToken="cookie_token=abc; ltuid=42"
    )
    seen: list[httpx.Request] = []
    wallet_calls = [0]

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        path = request.url.path
        if path.endswith("/combo/granter/login/webLogin"):
            return httpx.Response(
                200,
                json={
                    "retcode": 0,
                    "data": {
                        "app_id": 8,
                        "channel_id": 1,
                        "combo_token": "ct-hsr",
                        "open_id": "open-8",
                    },
                },
            )
        if path.endswith("/wallet/wallet/get"):
            wallet_calls[0] += 1
            free_time = 100 if wallet_calls[0] == 1 else 160
            return httpx.Response(
                200,
                json={
                    "retcode": 0,
                    "message": "OK",
                    "data": {
                        "free_time": {"free_time": free_time, "send_freetime": 0},
                        "coin": {"coin_num": 5},
                        "play_card": {"short_msg": "未开通"},
                    },
                },
            )
        if path.endswith("/gamer/api/listNotifications"):
            return httpx.Response(
                200,
                json={
                    "retcode": 0,
                    "message": "OK",
                    "data": {"list": [{"id": "notif-1", "msg": "{}"}]},
                },
            )
        if path.endswith("/gamer/api/ackNotification"):
            return httpx.Response(200, json={"retcode": 0, "message": "OK", "data": None})
        return httpx.Response(404)

    provider = sf.cloud_sr.CloudStarrailProvider(transport=httpx.MockTransport(handler))

    async def noop_sleep(_seconds):
        return None

    provider._sleep = noop_sleep

    async def run():
        return await provider.sign(
            sf.providers.ProviderContext(
                provider="cloud_starrail",
                account=account,
                target=provider.build_targets(account)[0],
            )
        )

    outcome = asyncio.run(run())
    assert len(outcome.results) == 1
    result = outcome.results[0]
    assert result.status == sf.state.RESULT_SUCCESS
    assert result.key == "cloud_starrail"
    assert result.name == "崩坏：星穹铁道·云游戏"
    assert result.reward == "新增 1 小时"
    assert wallet_calls[0] == 2

    ack_requests = [r for r in seen if r.url.path.endswith("/gamer/api/ackNotification")]
    assert len(ack_requests) == 1
    assert json.loads(ack_requests[0].content) == {"id": "notif-1"}

    list_requests = [r for r in seen if r.url.path.endswith("/gamer/api/listNotifications")]
    assert len(list_requests) == 1
    assert list_requests[0].url.params.get("status") == "NotificationStatusUnread"

    wallet_requests = [r for r in seen if r.url.path.endswith("/wallet/wallet/get")]
    assert len(wallet_requests) == 2
    api_headers = wallet_requests[0].headers
    assert api_headers.get("x-rpc-cg_game_biz") == "hkrpg_cn"
    assert api_headers.get("x-rpc-op_biz") == "clgm_hkrpg-cn"
    assert api_headers.get("x-rpc-app_id") == "8"
    combo = api_headers.get("x-rpc-combo_token", "")
    assert combo.startswith("ai=8;ci=1;oi=open-8;ct=ct-hsr;si=")
    assert combo.endswith(";bi=hkrpg_cn")


def test_cloud_starrail_expired_combo_token_maps_to_auth_error(sf):
    account = sf.accounts.AccountRecord(
        uid="u3",
        name="开拓者",
        MiyousheToken="ai=8;ci=1;oi=open-8;ct=ct-hsr;si=deadbeef;bi=hkrpg_cn",
    )
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200, json={"retcode": -100, "message": "登录已失效，请重新登录", "data": None}
        )

    provider = sf.cloud_sr.CloudStarrailProvider(transport=httpx.MockTransport(handler))

    async def run():
        return await provider.sign(
            sf.providers.ProviderContext(
                provider="cloud_starrail",
                account=account,
                target=provider.build_targets(account)[0],
            )
        )

    with pytest.raises(sf.state.SignError) as excinfo:
        asyncio.run(run())
    assert excinfo.value.code == sf.state.ERR_AUTH
    assert excinfo.value.retryable is False
    assert all(
        r.url.path.endswith("/wallet/wallet/get") and "/combo/granter/login/webLogin" not in r.url.path
        for r in seen
    )


# ── 森空岛短信验证码登录 ──────────────────────────────────────────────────────


def test_skland_sms_captcha_retry_and_login(sf, monkeypatch):
    seen: list[tuple[httpx.Request, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        seen.append((request, body))
        path = request.url.path
        if path.endswith("/send_phone_code"):
            if "captcha" not in body:
                return httpx.Response(
                    200,
                    json={
                        "status": 1,
                        "msg": "需要人机验证",
                        "data": {
                            "captcha": {
                                "gt": "gt-skland",
                                "challenge": "challenge-skland",
                                "success": 1,
                                "new_captcha": 1,
                            }
                        },
                    },
                )
            return httpx.Response(200, json={"status": 0, "msg": "OK"})
        if path.endswith("/token_by_phone_code"):
            return httpx.Response(200, json={"status": 0, "data": {"token": "oauth-sk"}})
        if path.endswith("/oauth2/v2/grant"):
            return httpx.Response(
                200, json={"status": 0, "data": {"code": "grant-code-1"}}
            )
        if path.endswith("/generate_cred_by_code"):
            return httpx.Response(
                200,
                json={
                    "status": 0,
                    "data": {"token": "cred-token", "cred": "cred-id", "userId": "uid-sk"},
                },
            )
        return httpx.Response(404)

    async def fake_device_id(_client, *, force=False):
        return "Bdevice-skland"

    monkeypatch.setattr(sf.skland, "_device_id", fake_device_id)
    provider = sf.skland.SklandProvider(transport=httpx.MockTransport(handler))

    with pytest.raises(sf.common.SmsCaptchaRequired) as excinfo:
        asyncio.run(provider.send_login_sms("13800138000", "device-1"))
    challenge = excinfo.value.challenge
    assert challenge == {
        "mode": "geetest3",
        "gt": "gt-skland",
        "challenge": "challenge-skland",
        "newCaptcha": True,
    }
    assert seen[-1][1] == {"phone": "13800138000", "type": 2}

    verification = {
        "geetest_challenge": "challenge-skland",
        "geetest_validate": "validate-1",
        "geetest_seccode": "seccode-1",
    }
    message = asyncio.run(
        provider.send_login_sms("13800138000", "device-1", verification)
    )
    assert "发送" in message
    assert seen[-1][1]["captcha"] == verification

    token = asyncio.run(
        provider.login_with_sms("13800138000", "123456", "device-1")
    )
    credential = json.loads(token)
    assert credential == {
        "oauthToken": "oauth-sk",
        "token": "cred-token",
        "cred": "cred-id",
        "userId": "uid-sk",
    }
    token_req, token_body = next(
        item for item in seen if item[0].url.path.endswith("/token_by_phone_code")
    )
    assert token_body == {"phone": "13800138000", "code": "123456"}
    assert token_req.headers.get("dId") == "device-1"
    grant_req, _ = next(
        item for item in seen if item[0].url.path.endswith("/oauth2/v2/grant")
    )
    assert grant_req.headers.get("dId") == "Bdevice-skland"


# ── 森空岛签到：凭据失效恢复 ──────────────────────────────────────────────────


def test_skland_json_object_classifies_auth_expired_codes(sf):
    skland = sf.skland
    for code, relogin in ((10000, False), (10002, True)):
        response = httpx.Response(
            200, json={"code": code, "message": "请求异常", "data": None}
        )
        with pytest.raises(skland._AuthExpired) as excinfo:
            skland._json_object(response)
        assert excinfo.value.relogin is relogin
        assert "请求异常" in str(excinfo.value)

    with pytest.raises(ValueError) as excinfo:
        skland._json_object(
            httpx.Response(200, json={"code": 10003, "message": "时间错误"})
        )
    assert not isinstance(excinfo.value, skland._AuthExpired)


def _skland_sign_harness(sf, monkeypatch, handler):
    async def fake_device_id(_client, *, force=False):
        return "Bdevice-skland"

    monkeypatch.setattr(sf.skland, "_device_id", fake_device_id)
    provider = sf.skland.SklandProvider(
        transport=httpx.MockTransport(handler), sleep=lambda _seconds: None
    )
    account = sf.accounts.AccountRecord(
        uid="u-skland",
        name="Vicky718",
        SklandToken=json.dumps(
            {
                "oauthToken": "oauth-1",
                "token": "old-sign-token",
                "cred": "cred-1",
                "userId": "uid-1",
            }
        ),
        game_switches={"skland:endfield": False},
    )
    updates: list[tuple[str, str]] = []
    ctx = sf.providers.ProviderContext(
        provider="skland",
        account=account,
        target=provider.build_targets(account)[0],
        update_token=lambda field, value: updates.append((field, value)),
    )
    return provider, ctx, updates


def test_skland_sign_refreshes_expired_sign_token(sf, monkeypatch):
    events: list[tuple[str, str]] = []
    binding_calls = 0
    refresh_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal binding_calls
        path = request.url.path
        events.append((request.method, path))
        if request.method == "HEAD":
            return httpx.Response(
                200, headers={"Date": "Thu, 31 Dec 2026 01:00:00 GMT"}
            )
        if path == "/api/v1/auth/refresh":
            refresh_requests.append(request)
            return httpx.Response(
                200,
                json={"code": 0, "message": "OK", "data": {"token": "new-sign-token"}},
            )
        if path == "/api/v1/game/player/binding":
            binding_calls += 1
            if binding_calls == 1:
                return httpx.Response(
                    200, json={"code": 10000, "message": "请求异常", "data": None}
                )
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "list": [
                            {
                                "appCode": "arknights",
                                "bindingList": [
                                    {"uid": "123", "gameId": "1", "nickName": "博士"}
                                ],
                            }
                        ]
                    },
                },
            )
        if path == "/api/v1/game/attendance":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "awards": [{"resource": {"name": "合成玉"}, "count": 100}]
                    },
                },
            )
        return httpx.Response(404)

    provider, ctx, updates = _skland_sign_harness(sf, monkeypatch, handler)
    outcome = asyncio.run(provider.sign(ctx))

    assert [(r.name, r.status, r.reward) for r in outcome.results] == [
        ("明日方舟·博士", sf.state.RESULT_SUCCESS, "合成玉×100")
    ]
    assert ("GET", "/api/v1/auth/refresh") in events
    assert events.index(("GET", "/api/v1/auth/refresh")) < max(
        index
        for index, event in enumerate(events)
        if event == ("GET", "/api/v1/game/player/binding")
    )
    refresh_request = refresh_requests[0]
    assert refresh_request.headers.get("cred") == "cred-1"
    assert refresh_request.headers.get("sign") in (None, "")
    assert refresh_request.headers.get("dId") in (None, "")
    assert len(updates) == 1
    field, value = updates[0]
    assert field == "SklandToken"
    assert json.loads(value) == {
        "oauthToken": "oauth-1",
        "token": "new-sign-token",
        "cred": "cred-1",
        "userId": "uid-1",
    }


def test_skland_sign_recovers_from_http_401_auth_expired(sf, monkeypatch):
    """真实上游形态：signToken 过期是 HTTP 401 + code 10000 + “请求异常”，应续期后重试成功。"""

    events: list[tuple[str, str]] = []
    binding_calls = 0
    refresh_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal binding_calls
        path = request.url.path
        events.append((request.method, path))
        if request.method == "HEAD":
            return httpx.Response(
                200, headers={"Date": "Thu, 31 Dec 2026 01:00:00 GMT"}
            )
        if path == "/api/v1/auth/refresh":
            refresh_requests.append(request)
            return httpx.Response(
                200,
                json={"code": 0, "message": "OK", "data": {"token": "new-sign-token"}},
            )
        if path == "/api/v1/game/player/binding":
            binding_calls += 1
            if binding_calls == 1:
                return httpx.Response(
                    401,
                    json={"code": 10000, "message": "请求异常", "data": None},
                )
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "list": [
                            {
                                "appCode": "arknights",
                                "bindingList": [
                                    {"uid": "123", "gameId": "1", "nickName": "博士"}
                                ],
                            }
                        ]
                    },
                },
            )
        if path == "/api/v1/game/attendance":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "awards": [{"resource": {"name": "合成玉"}, "count": 100}]
                    },
                },
            )
        return httpx.Response(404)

    provider, ctx, updates = _skland_sign_harness(sf, monkeypatch, handler)
    outcome = asyncio.run(provider.sign(ctx))

    assert [(r.name, r.status, r.reward) for r in outcome.results] == [
        ("明日方舟·博士", sf.state.RESULT_SUCCESS, "合成玉×100")
    ]
    assert ("GET", "/api/v1/auth/refresh") in events
    assert events.index(("GET", "/api/v1/auth/refresh")) < max(
        index
        for index, event in enumerate(events)
        if event == ("GET", "/api/v1/game/player/binding")
    )
    refresh_request = refresh_requests[0]
    assert refresh_request.headers.get("cred") == "cred-1"
    assert refresh_request.headers.get("sign") in (None, "")
    assert refresh_request.headers.get("dId") in (None, "")
    assert len(updates) == 1
    field, value = updates[0]
    assert field == "SklandToken"
    assert json.loads(value) == {
        "oauthToken": "oauth-1",
        "token": "new-sign-token",
        "cred": "cred-1",
        "userId": "uid-1",
    }


def test_skland_sign_reissues_cred_when_login_expired(sf, monkeypatch):
    events: list[tuple[str, str]] = []
    grant_bodies: list[dict] = []
    binding_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal binding_calls
        path = request.url.path
        events.append((request.method, path))
        if request.method == "HEAD":
            return httpx.Response(
                200, headers={"Date": "Thu, 31 Dec 2026 01:00:00 GMT"}
            )
        if path == "/api/v1/auth/refresh":
            events.append(("REFRESH", "unexpected"))
            return httpx.Response(500)
        if path == "/user/oauth2/v2/grant":
            grant_bodies.append(json.loads(request.content or b"{}"))
            return httpx.Response(200, json={"status": 0, "data": {"code": "grant-9"}})
        if path == "/web/v1/user/auth/generate_cred_by_code":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "token": "fresh-token",
                        "cred": "fresh-cred",
                        "userId": "uid-1",
                    },
                },
            )
        if path == "/api/v1/game/player/binding":
            binding_calls += 1
            if binding_calls == 1:
                return httpx.Response(
                    200, json={"code": 10002, "message": "请重新登录", "data": None}
                )
            assert request.headers.get("cred") == "fresh-cred"
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "list": [
                            {
                                "appCode": "arknights",
                                "bindingList": [
                                    {"uid": "123", "gameId": "1", "nickName": "博士"}
                                ],
                            }
                        ]
                    },
                },
            )
        if path == "/api/v1/game/attendance":
            return httpx.Response(200, json={"code": 0, "data": {"awards": []}})
        return httpx.Response(404)

    provider, ctx, updates = _skland_sign_harness(sf, monkeypatch, handler)
    outcome = asyncio.run(provider.sign(ctx))

    assert outcome.results[0].status == sf.state.RESULT_SUCCESS
    assert ("REFRESH", "unexpected") not in events
    assert grant_bodies == [{"appCode": "4ca99fa6b56cc2ba", "token": "oauth-1", "type": 0}]
    assert updates and json.loads(updates[0][1])["cred"] == "fresh-cred"
    assert json.loads(updates[0][1])["token"] == "fresh-token"


def test_skland_sign_reports_auth_error_when_recovery_impossible(sf, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "HEAD":
            return httpx.Response(
                200, headers={"Date": "Thu, 31 Dec 2026 01:00:00 GMT"}
            )
        if path == "/api/v1/auth/refresh":
            return httpx.Response(
                401, json={"code": 10002, "message": "登录已失效", "data": None}
            )
        if path == "/api/v1/game/player/binding":
            return httpx.Response(
                200, json={"code": 10000, "message": "请求异常", "data": None}
            )
        return httpx.Response(404)

    async def fake_device_id(_client, *, force=False):
        return "Bdevice-skland"

    monkeypatch.setattr(sf.skland, "_device_id", fake_device_id)
    provider = sf.skland.SklandProvider(
        transport=httpx.MockTransport(handler), sleep=lambda _seconds: None
    )
    account = sf.accounts.AccountRecord(
        uid="u-skland",
        name="Vicky718",
        SklandToken=json.dumps({"token": "old-sign-token", "cred": "cred-1"}),
        game_switches={"skland:endfield": False},
    )
    ctx = sf.providers.ProviderContext(
        provider="skland",
        account=account,
        target=provider.build_targets(account)[0],
    )
    with pytest.raises(sf.state.SignError) as excinfo:
        asyncio.run(provider.sign(ctx))
    assert excinfo.value.code == sf.state.ERR_AUTH
    assert excinfo.value.retryable is False
    assert "重新登录" in str(excinfo.value)


# ── 森空岛签到：User-Agent 被风控时的兜底切换 ─────────────────────────────────


def test_skland_ua_suspicion_marks_block_pages_and_ignores_already_signed(sf):
    skland = sf.skland
    blocked = httpx.Response(403, text="<html>Forbidden</html>", headers={"content-type": "text/html"})
    assert "HTTP 403" in skland._ua_suspicion(blocked, None)
    too_many = httpx.Response(429, json={"code": 429, "message": "Too Many Requests"})
    # HTTP 429 属于频率限制，由退避重试处理，不再当作 UA 风控触发档案切换
    assert skland._ua_suspicion(too_many, too_many.json()) == ""
    too_many_page = httpx.Response(429, text="<html>rate limited</html>")
    assert skland._ua_suspicion(too_many_page, None) == ""
    # 正常的业务失败（如凭据失效、重复签到）不应当作 UA 拦截，交给上层按凭据/业务语义处理
    auth = httpx.Response(200, json={"code": 10000, "message": "请求异常"})
    assert skland._ua_suspicion(auth, auth.json()) == ""
    assert skland._ua_suspicion(auth, auth.json(), include_business=True) == "请求异常"
    done = httpx.Response(200, json={"code": 10001, "message": "请勿重复签到"})
    assert skland._ua_suspicion(done, done.json(), include_business=True) == ""


def test_skland_signed_request_falls_back_to_alt_ua_on_block(sf, monkeypatch):
    primary, fallback = sf.skland.SIGNED_PROFILES[0], sf.skland.SIGNED_PROFILES[1]
    seen: list[tuple[str, str, str, str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "HEAD":
            return httpx.Response(200, headers={"Date": "Thu, 31 Dec 2026 01:00:00 GMT"})
        ua = request.headers.get("user-agent", "")
        seen.append(
            (
                request.method,
                path,
                ua,
                request.headers.get("vName", ""),
                request.headers.get("platform", ""),
            )
        )
        if ua == primary["user_agent"]:
            # 主档 UA 被 WAF 拦截：返回 HTML 拦截页
            return httpx.Response(
                403, text="<html>Forbidden</html>", headers={"content-type": "text/html"}
            )
        assert request.headers.get("vCode") == fallback["vcode"]
        assert request.headers.get("vName") == fallback["version"]
        if path == "/api/v1/game/player/binding":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "list": [
                            {
                                "appCode": "arknights",
                                "bindingList": [
                                    {"uid": "123", "gameId": "1", "nickName": "博士"}
                                ],
                            }
                        ]
                    },
                },
            )
        if path == "/api/v1/game/attendance":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {"awards": [{"resource": {"name": "合成玉"}, "count": 100}]},
                },
            )
        return httpx.Response(404)

    provider, ctx, updates = _skland_sign_harness(sf, monkeypatch, handler)
    outcome = asyncio.run(provider.sign(ctx))

    assert [(r.name, r.status, r.reward) for r in outcome.results] == [
        ("明日方舟·博士", sf.state.RESULT_SUCCESS, "合成玉×100")
    ]
    # 主档被拦截 → 换备用 UA 档案重试绑定查询 → 后续签到请求沿用备用档案
    assert seen == [
        ("GET", "/api/v1/game/player/binding", primary["user_agent"], primary["version"], primary["platform"]),
        ("GET", "/api/v1/game/player/binding", fallback["user_agent"], fallback["version"], fallback["platform"]),
        ("POST", "/api/v1/game/attendance", fallback["user_agent"], fallback["version"], fallback["platform"]),
    ]
    # 走的是 UA 兜底，凭据本身没有被续期/重签
    assert len(updates) == 1
    saved = json.loads(updates[0][1])
    assert saved["token"] == "old-sign-token"
    assert saved["cred"] == "cred-1"


def test_skland_signed_request_reports_block_after_all_ua_profiles(sf, monkeypatch):
    tried: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "HEAD":
            return httpx.Response(200, headers={"Date": "Thu, 31 Dec 2026 01:00:00 GMT"})
        tried.append(request.headers.get("user-agent", ""))
        return httpx.Response(
            403, text="<html>Forbidden</html>", headers={"content-type": "text/html"}
        )

    provider, ctx, _updates = _skland_sign_harness(sf, monkeypatch, handler)
    outcome = asyncio.run(provider.sign(ctx))

    assert tried == [profile["user_agent"] for profile in sf.skland.SIGNED_PROFILES]
    assert len(outcome.results) == 1
    assert outcome.results[0].status == sf.state.RESULT_FAILED
    assert "HTTP 403" in outcome.results[0].reason
    assert "UA" in outcome.results[0].reason


def test_skland_sign_falls_back_to_alt_ua_after_credential_recovery(sf, monkeypatch):
    primary, fallback = sf.skland.SIGNED_PROFILES[0], sf.skland.SIGNED_PROFILES[1]
    binding_calls: list[tuple[str, str, str]] = []
    attendance_calls: list[str] = []
    events: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "HEAD":
            return httpx.Response(200, headers={"Date": "Thu, 31 Dec 2026 01:00:00 GMT"})
        ua = request.headers.get("user-agent", "")
        if path == "/api/v1/auth/refresh":
            events.append("refresh")
            return httpx.Response(
                200, json={"code": 0, "message": "OK", "data": {"token": "refreshed-token"}}
            )
        if path == "/user/oauth2/v2/grant":
            events.append("grant")
            return httpx.Response(200, json={"status": 0, "data": {"code": "grant-1"}})
        if path == "/web/v1/user/auth/generate_cred_by_code":
            events.append("cred_by_code")
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {"token": "fresh-token", "cred": "fresh-cred", "userId": "uid-1"},
                },
            )
        if path == "/api/v1/game/player/binding":
            binding_calls.append(
                (ua, request.headers.get("vName", ""), request.headers.get("vCode", ""))
            )
            if ua == primary["user_agent"]:
                # 主档 UA 始终被上游报「请求异常」(10000)，但凭据本身有效
                return httpx.Response(
                    200, json={"code": 10000, "message": "请求异常", "data": None}
                )
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "list": [
                            {
                                "appCode": "arknights",
                                "bindingList": [
                                    {"uid": "123", "gameId": "1", "nickName": "博士"}
                                ],
                            }
                        ]
                    },
                },
            )
        if path == "/api/v1/game/attendance":
            attendance_calls.append(ua)
            return httpx.Response(200, json={"code": 0, "data": {"awards": []}})
        return httpx.Response(404)

    provider, ctx, updates = _skland_sign_harness(sf, monkeypatch, handler)
    outcome = asyncio.run(provider.sign(ctx))

    assert outcome.results[0].status == sf.state.RESULT_SUCCESS
    # 先按原流程续期 + 重签凭据，仍失败后才切换备用 UA 档案兜底
    assert events == ["refresh", "grant", "cred_by_code"]
    assert [call[0] for call in binding_calls] == [
        primary["user_agent"],
        primary["user_agent"],
        primary["user_agent"],
        fallback["user_agent"],
    ]
    assert binding_calls[-1] == (fallback["user_agent"], fallback["version"], fallback["vcode"])
    assert attendance_calls == [fallback["user_agent"]]
    assert updates and json.loads(updates[0][1])["cred"] == "fresh-cred"


def test_skland_grant_code_falls_back_to_browser_ua(sf):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if "SKLand/" in request.headers.get("user-agent", ""):
            return httpx.Response(
                403, text="<html>blocked</html>", headers={"content-type": "text/html"}
            )
        return httpx.Response(200, json={"status": 0, "data": {"code": "grant-1"}})

    async def run() -> str:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await sf.skland._grant_code(client, "oauth-1", "Bdevice-1")

    assert asyncio.run(run()) == "grant-1"
    assert len(seen) == 2
    assert "SKLand/1.52.1" in seen[0].headers["user-agent"]
    assert seen[0].headers.get("dId") == "Bdevice-1"
    assert seen[1].headers["user-agent"] == sf.skland.BROWSER_ENV["ua"]
    assert seen[1].headers.get("dId") == "Bdevice-1"


def test_skland_cred_by_code_falls_back_to_alt_browser_ua(sf):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.headers.get("user-agent") == sf.skland.WEB_USER_AGENTS[0]:
            return httpx.Response(
                403, text="<html>blocked</html>", headers={"content-type": "text/html"}
            )
        return httpx.Response(
            200,
            json={
                "code": 0,
                "data": {"token": "cred-token", "cred": "cred-id", "userId": "uid-1"},
            },
        )

    async def run() -> dict:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await sf.skland._cred_by_code(client, "grant-1", "Bdevice-1")

    data = asyncio.run(run())
    assert data["cred"] == "cred-id"
    assert [request.headers["user-agent"] for request in seen] == list(
        sf.skland.WEB_USER_AGENTS
    )
    assert seen[1].headers.get("dId") == "Bdevice-1"


def test_skland_device_id_uses_browser_ua_and_falls_back(sf, monkeypatch):
    monkeypatch.setattr(sf.skland, "_device_cache", None)
    monkeypatch.setattr(sf.skland, "_device_lock", None)
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if len(seen) == 1:
            # 首个 UA 的请求被 WAF 拦成 HTML 页面
            return httpx.Response(
                200, text="<html>blocked</html>", headers={"content-type": "text/html"}
            )
        return httpx.Response(200, json={"code": 1100, "detail": {"deviceId": "dev-1"}})

    async def run() -> str:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await sf.skland._device_id(client, force=True)

    assert asyncio.run(run()) == "Bdev-1"
    assert len(seen) == 2
    # 设备指纹请求不再裸奔 httpx 默认 UA，且 ua 字段与请求头保持一致
    assert seen[0].headers["user-agent"] == sf.skland.BROWSER_ENV["ua"]
    assert seen[0].headers.get("referer") == "https://www.skland.com/"
    assert seen[1].headers["user-agent"] == sf.skland.WEB_USER_AGENTS[0]
    for request in seen:
        assert "python-httpx" not in request.headers["user-agent"].lower()
        body = json.loads(request.content)
        assert body.get("data") and body.get("ep")


def test_skland_refresh_token_falls_back_to_alt_ua_on_block(sf):
    primary, fallback = sf.skland.SIGNED_PROFILES[0], sf.skland.SIGNED_PROFILES[1]
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("user-agent", ""))
        if request.headers.get("user-agent") == primary["user_agent"]:
            return httpx.Response(
                403, text="<html>blocked</html>", headers={"content-type": "text/html"}
            )
        return httpx.Response(
            200, json={"code": 0, "message": "OK", "data": {"token": "new-sign-token"}}
        )

    async def run() -> dict[str, str]:
        provider = sf.skland.SklandProvider()
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await provider._refresh(
                client,
                {
                    "oauthToken": "",
                    "cred": "cred-1",
                    "token": "old-sign-token",
                    "userId": "uid-1",
                },
            )

    refreshed = asyncio.run(run())
    assert seen == [primary["user_agent"], fallback["user_agent"]]
    assert refreshed["token"] == "new-sign-token"
    assert refreshed["cred"] == "cred-1"


def test_skland_refresh_without_oauth_token_falls_back_to_alt_ua(sf, monkeypatch):
    primary, fallback = sf.skland.SIGNED_PROFILES[0], sf.skland.SIGNED_PROFILES[1]
    binding_headers: list[tuple[str, str]] = []
    refresh_uas: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "HEAD":
            return httpx.Response(
                200, headers={"Date": "Thu, 31 Dec 2026 01:00:00 GMT"}
            )
        ua = request.headers.get("user-agent", "")
        if path == "/api/v1/auth/refresh":
            refresh_uas.append(ua)
            if ua == primary["user_agent"]:
                return httpx.Response(
                    403, text="<html>blocked</html>", headers={"content-type": "text/html"}
                )
            return httpx.Response(
                200,
                json={"code": 0, "message": "OK", "data": {"token": "refreshed-token"}},
            )
        if path == "/api/v1/game/player/binding":
            binding_headers.append((ua, request.headers.get("cred", "")))
            if ua == primary["user_agent"]:
                return httpx.Response(
                    200, json={"code": 10000, "message": "请求异常", "data": None}
                )
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "list": [
                            {
                                "appCode": "arknights",
                                "bindingList": [
                                    {"uid": "123", "gameId": "1", "nickName": "博士"}
                                ],
                            }
                        ]
                    },
                },
            )
        if path == "/api/v1/game/attendance":
            assert ua == fallback["user_agent"]
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {"awards": [{"resource": {"name": "合成玉"}, "count": 100}]},
                },
            )
        return httpx.Response(404)

    async def fake_device_id(_client, *, force=False):
        return "Bdevice-skland"

    monkeypatch.setattr(sf.skland, "_device_id", fake_device_id)
    provider = sf.skland.SklandProvider(
        transport=httpx.MockTransport(handler), sleep=lambda _seconds: None
    )
    account = sf.accounts.AccountRecord(
        uid="u-skland",
        name="Vicky718",
        SklandToken=json.dumps({"token": "old-sign-token", "cred": "cred-1"}),
        game_switches={"skland:endfield": False},
    )
    updates: list[tuple[str, str]] = []
    ctx = sf.providers.ProviderContext(
        provider="skland",
        account=account,
        target=provider.build_targets(account)[0],
        update_token=lambda field, value: updates.append((field, value)),
    )
    outcome = asyncio.run(provider.sign(ctx))

    assert [(r.name, r.status, r.reward) for r in outcome.results] == [
        ("明日方舟·博士", sf.state.RESULT_SUCCESS, "合成玉×100")
    ]
    # 只有 cred/signToken 的老凭据：主档刷新被 WAF 拦截时切备用 UA 档案续期，
    # 之后主档仍报「请求异常」再由备用 UA 档案完成签到并回写新的 signToken
    assert refresh_uas == [primary["user_agent"], fallback["user_agent"]]
    assert binding_headers == [
        (primary["user_agent"], "cred-1"),
        (primary["user_agent"], "cred-1"),
        (fallback["user_agent"], "cred-1"),
    ]
    assert json.loads(updates[0][1]) == {"token": "refreshed-token", "cred": "cred-1"}


def test_skland_query_qr_login_falls_back_to_alt_ua(sf):
    uas: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        uas.append(request.headers.get("user-agent", ""))
        if len(uas) == 1:
            return httpx.Response(
                403, text="<html>blocked</html>", headers={"content-type": "text/html"}
            )
        return httpx.Response(
            200,
            text=json.dumps({"status": "1", "message": "已扫码，待确认"}),
            headers={"content-type": "text/plain"},
        )

    provider = sf.skland.SklandProvider(transport=httpx.MockTransport(handler))
    result = asyncio.run(provider.query_qr_login("scan-123"))

    assert result["status"] == "Scanned"
    assert uas == list(sf.skland.HYPERGRYPH_USER_AGENTS)


# ── 米游社短信验证码登录（x-rpc-aigis 极验 v4） ───────────────────────────────


def test_miyoushe_sms_aigis_challenge_and_login(sf):
    seen: list[tuple[str, httpx.Request, dict]] = []
    aigis_raw = json.dumps(
        {
            "session_id": "aigis-session-1",
            "data": json.dumps(
                {
                    "gt": "gt-mhy",
                    "risk_type": "slide",
                    "success": 1,
                    "new_captcha": 1,
                    "use_v4": True,
                }
            ),
        },
        separators=(",", ":"),
    )

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        path = request.url.path
        seen.append((path, request, body))
        if path.endswith("/verifier/createLoginCaptcha"):
            if request.headers.get("x-rpc-aigis") != "aigis-session-1;ticket-b64":
                return httpx.Response(
                    200,
                    json={"retcode": -3101, "message": "请求频繁，请稍后再试", "data": None},
                    headers={"x-rpc-aigis": aigis_raw},
                )
            return httpx.Response(
                200,
                json={
                    "retcode": 0,
                    "message": "OK",
                    "data": {"action_type": "action-1", "countdown": 60},
                },
            )
        if path.endswith("/app/loginByMobileCaptcha"):
            return httpx.Response(
                200,
                json={
                    "retcode": 0,
                    "message": "OK",
                    "data": {
                        "token": {"token": "stoken-sms", "token_type": 1},
                        "user_info": {"mid": "mid-1", "aid": "aid-1"},
                    },
                },
            )
        if path.endswith("/web/createQRLogin"):
            return httpx.Response(
                200, json={"retcode": 0, "data": {"ticket": "web-ticket", "url": "x"}}
            )
        if path.endswith("/app/scanQRLogin") or path.endswith("/app/confirmQRLogin"):
            return httpx.Response(200, json={"retcode": 0, "data": None})
        if path.endswith("/web/queryQRLoginStatus"):
            return httpx.Response(
                200,
                json={"retcode": 0, "data": {"status": "Confirmed"}},
                headers=[("set-cookie", "cookie_token=cookie-web-1; Path=/; HttpOnly")],
            )
        return httpx.Response(404)

    provider = sf.miyoushe.MiyousheProvider(transport=httpx.MockTransport(handler))
    with pytest.raises(sf.common.SmsCaptchaRequired) as excinfo:
        asyncio.run(provider.send_login_sms("13800138000", "device-abc"))
    challenge = excinfo.value.challenge
    assert challenge["mode"] == "aigis"
    assert challenge["sessionId"] == "aigis-session-1"
    assert challenge["gt"] == "gt-mhy"
    assert challenge["riskType"] == "slide"
    first_path, first_req, first_body = seen[-1]
    assert first_path.endswith("/verifier/createLoginCaptcha")
    assert first_req.headers.get("x-rpc-game_biz") == "hk4e_cn"
    assert "13800138000" not in json.dumps(first_body)
    import base64

    assert len(base64.b64decode(first_body["mobile"])) == 128

    sent = asyncio.run(
        provider.send_login_sms(
            "13800138000", "device-abc", {"aigis": "aigis-session-1;ticket-b64"}
        )
    )
    assert sent["actionType"] == "action-1"
    assert sent["aigis"] == "aigis-session-1;ticket-b64"
    send_req = seen[-1][1]
    assert send_req.headers.get("x-rpc-aigis") == "aigis-session-1;ticket-b64"

    token = asyncio.run(
        provider.login_with_sms(
            "13800138000",
            "123456",
            "device-abc",
            action_type="action-1",
            aigis="aigis-session-1;ticket-b64",
        )
    )
    assert "stoken_v2=stoken-sms" in token
    assert "mid=mid-1" in token
    assert "stuid=aid-1" in token
    assert "cookie_token=cookie-web-1" in token
    login_req = next(
        req for path, req, _ in seen if path.endswith("/app/loginByMobileCaptcha")
    )
    login_body = next(
        body for path, _, body in seen if path.endswith("/app/loginByMobileCaptcha")
    )
    assert login_req.headers.get("x-rpc-aigis") == "aigis-session-1;ticket-b64"
    assert login_body["action_type"] == "action-1"
    assert login_body["captcha"] == "123456"
    assert "13800138000" not in json.dumps(login_body)


# ── 短信登录会话管理器 ────────────────────────────────────────────────────────


class _FakeQrProvider:
    name = "miyoushe"
    label = "米游社"

    def __init__(self) -> None:
        self.polls = 0

    def build_targets(self, account):
        return []

    async def sign(self, ctx):
        raise NotImplementedError

    async def create_qr_login(self):
        return {"ticket": "ticket-1", "qrUrl": "https://example.test/qr", "device": "dev"}

    async def query_qr_login(self, ticket, device):
        self.polls += 1
        if self.polls == 1:
            return {"status": "Init"}
        return {
            "status": "Confirmed",
            "token": "qr-token-secret",
            "tokenField": "MiyousheToken",
        }


def test_qr_login_manager_returns_credential_reference_not_token(sf):
    original = sf.providers.get_provider("miyoushe")
    fake = _FakeQrProvider()
    sf.providers.register_provider(fake, override=True)
    try:
        pending = sf.credentials.PendingTokenStore()
        manager = sf.qr.QrLoginManager(pending_store=pending)
        started = asyncio.run(manager.start("miyoushe", uid="new-account"))
        polled = asyncio.run(manager.poll(started["loginId"]))
        assert polled["status"] == "Init"
        confirmed = asyncio.run(manager.poll(started["loginId"]))
        assert confirmed["status"] == "Confirmed"
        assert "token" not in confirmed
        assert "qr-token-secret" not in json.dumps(confirmed, ensure_ascii=False)
        credential_id = confirmed["credentialId"]
        assert credential_id and "qr-token-secret" not in credential_id
        assert confirmed["account"] is None
        assert pending.pop(credential_id) == ("MiyousheToken", "qr-token-secret")
        assert pending.pop(credential_id) is None

        # 已存在账号：Token 直接写入账号，只返回公开信息
        written: list[tuple] = []

        def writer(uid, field, token):
            written.append((uid, field, token))
            return {"uid": uid, "name": "已有号", "tokens": {"MiyousheToken": True}}

        manager2 = sf.qr.QrLoginManager(pending_store=pending, token_writer=writer)
        started2 = asyncio.run(manager2.start("miyoushe", uid="existing"))
        asyncio.run(manager2.poll(started2["loginId"]))
        result = asyncio.run(manager2.poll(started2["loginId"]))
        assert result["status"] == "Confirmed"
        assert "token" not in result
        assert result["credentialId"] == ""
        assert result["account"]["uid"] == "existing"
        assert written == [("existing", "MiyousheToken", "qr-token-secret")]
        assert len(pending) == 0

        # 异步 token_writer（service.apply_login_token）同样被等待，结果完整带回
        written_async: list[tuple] = []

        async def async_writer(uid, field, token):
            written_async.append((uid, field, token))
            return {"uid": uid, "name": "已有号", "tokens": {"MiyousheToken": True}}

        fake.polls = 0
        manager3 = sf.qr.QrLoginManager(
            pending_store=pending, token_writer=async_writer
        )
        started3 = asyncio.run(manager3.start("miyoushe", uid="existing-async"))
        asyncio.run(manager3.poll(started3["loginId"]))
        result3 = asyncio.run(manager3.poll(started3["loginId"]))
        assert result3["status"] == "Confirmed"
        assert result3["account"]["uid"] == "existing-async"
        assert result3["credentialId"] == ""
        assert written_async == [
            ("existing-async", "MiyousheToken", "qr-token-secret")
        ]
    finally:
        if original is not None:
            sf.providers.register_provider(original, override=True)
        else:
            sf.providers.unregister_provider("miyoushe")


class _FakeProvider:
    def __init__(self, name: str) -> None:
        self.name = name
        self.label = name
        self.send_calls: list[tuple] = []
        self.login_calls: list[tuple] = []

    def build_targets(self, account):
        return []

    async def sign(self, ctx):
        raise NotImplementedError

    async def send_login_sms(self, *args):
        self.send_calls.append(args)
        return "验证码已发送"

    async def login_with_sms(self, *args):
        self.login_calls.append(args)
        return "fake-credential"


def test_sms_login_manager_sessions_and_cooldown(sf):
    registry = sf.providers
    kuro = _FakeProvider("kuro")
    taygedo = _FakeProvider("taygedo")
    registry.register_provider(kuro, override=True)
    registry.register_provider(taygedo, override=True)
    try:
        manager = sf.sms.SmsLoginManager(send_interval=60)
        with pytest.raises(ValueError):
            manager.start("unknown", "13800138000")
        with pytest.raises(ValueError):
            manager.start("kuro", "12345")

        started = manager.start("kuro", "13800138000")
        assert started["needCaptcha"] is True
        assert started["captchaId"] == sf.kuro.KURO_CAPTCHA_ID
        login_id = started["loginId"]

        with pytest.raises(ValueError):
            asyncio.run(manager.send(login_id, None))
        assert kuro.send_calls == []

        verification = {
            "captcha_id": sf.kuro.KURO_CAPTCHA_ID,
            "lot_number": "l",
            "pass_token": "p",
            "gen_time": "1",
            "captcha_output": "o",
        }
        sent = asyncio.run(manager.send(login_id, verification))
        assert sent["sent"] is True
        assert len(kuro.send_calls) == 1
        assert kuro.send_calls[0][0] == "13800138000"
        assert kuro.send_calls[0][1] == verification
        with pytest.raises(ValueError):
            asyncio.run(manager.send(login_id, verification))

        with pytest.raises(ValueError):
            asyncio.run(manager.login(login_id, "123"))
        result = asyncio.run(manager.login(login_id, "123456"))
        assert result["tokenField"] == "KuroToken"
        assert "token" not in result
        credential_id = result["credentialId"]
        assert credential_id and "fake-credential" not in credential_id
        assert manager._pending.pop(credential_id) == ("KuroToken", "fake-credential")
        assert manager._pending.pop(credential_id) is None
        assert kuro.login_calls[-1][1] == "123456"
        assert len(kuro.login_calls[-1]) == 4
        with pytest.raises(ValueError):
            asyncio.run(manager.login(login_id, "123456"))

        tg = manager.start("taygedo", "13900139000")
        assert tg["needCaptcha"] is False
        asyncio.run(manager.send(tg["loginId"], None))
        assert taygedo.send_calls[-1][0] == "13900139000"
        result = asyncio.run(manager.login(tg["loginId"], "1234"))
        assert result["tokenField"] == "TaygedoToken"
        assert len(taygedo.login_calls[-1]) == 3
        assert manager.cancel("missing") is False
    finally:
        registry.unregister_provider("kuro")
        registry.unregister_provider("taygedo")


def test_sms_login_manager_dynamic_captcha_and_metadata(sf):
    registry = sf.providers
    captcha_required = sf.common.SmsCaptchaRequired

    class _DynamicProvider(_FakeProvider):
        async def send_login_sms(self, *args):
            self.send_calls.append(args)
            if args[2] is None:
                raise captcha_required(
                    "需要完成安全验证",
                    {"mode": "aigis", "sessionId": "sess-1", "gt": "gt-1", "riskType": "slide"},
                )
            return {
                "message": "验证码已发送",
                "actionType": "action-9",
                "aigis": args[2]["aigis"],
            }

        async def login_with_sms(self, *args, **kwargs):
            self.login_calls.append((args, kwargs))
            return "miyoushe-cookie"

    miyoushe = _DynamicProvider("miyoushe")
    registry.register_provider(miyoushe, override=True)
    try:
        manager = sf.sms.SmsLoginManager(send_interval=0)
        started = manager.start("miyoushe", "13800138000")
        assert started["needCaptcha"] is False
        login_id = started["loginId"]

        pending = asyncio.run(manager.send(login_id, None))
        assert pending["needCaptcha"] is True
        assert pending["sent"] is False
        assert pending["captcha"] == {
            "mode": "aigis",
            "sessionId": "sess-1",
            "gt": "gt-1",
            "riskType": "slide",
        }
        with pytest.raises(ValueError):
            asyncio.run(manager.login(login_id, "123456"))

        sent = asyncio.run(
            manager.send(login_id, {"aigis": "sess-1;dGlja2V0"})
        )
        assert sent["sent"] is True
        assert sent["needCaptcha"] is False
        assert len(miyoushe.send_calls) == 2

        result = asyncio.run(manager.login(login_id, "123456"))
        assert result["tokenField"] == "MiyousheToken"
        assert "token" not in result
        assert manager._pending.pop(result["credentialId"]) == (
            "MiyousheToken",
            "miyoushe-cookie",
        )
        args, kwargs = miyoushe.login_calls[-1]
        assert args[0] == "13800138000"
        assert args[1] == "123456"
        assert kwargs == {"action_type": "action-9", "aigis": "sess-1;dGlja2V0"}
    finally:
        registry.unregister_provider("miyoushe")


# ── 其他社区 / 云游戏：HTTP 429 限流退避与钱包入账复核 ────────────────────────


def _recording_sleep():
    waits: list[float] = []

    async def _sleep(seconds):
        waits.append(float(seconds))

    return waits, _sleep


def _cloud_genshin_account(sf):
    return sf.accounts.AccountRecord(
        uid="u-cloud",
        name="云玩家",
        MiyousheToken="ai=4;ci=1;oi=open-9;ct=ct-1;si=sig;bi=hk4e_cn",
    )


def _wallet_response(free_time: int, send_freetime: int) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "retcode": 0,
            "message": "OK",
            "data": {
                "free_time": {
                    "free_time": free_time,
                    "send_freetime": send_freetime,
                },
                "coin": {"coin_num": 5},
                "play_card": {"short_msg": "未开通"},
            },
        },
    )


def _cloud_genshin_handler(wallet_calls, states):
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/wallet/wallet/get"):
            index = wallet_calls[0]
            wallet_calls[0] += 1
            state = states[min(index, len(states) - 1)]
            if isinstance(state, httpx.Response):
                return state
            return _wallet_response(*state)
        if path.endswith("/gamer/api/listNotifications"):
            return httpx.Response(
                200,
                json={
                    "retcode": 0,
                    "message": "OK",
                    "data": {"list": [{"id": "notif-1", "msg": "{}"}]},
                },
            )
        if path.endswith("/gamer/api/ackNotification"):
            return httpx.Response(200, json={"retcode": 0, "message": "OK", "data": None})
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    return handler


def test_cloud_genshin_rate_limit_retries_and_detects_send_freetime(sf):
    wallet_calls = [0]
    waits, sleep = _recording_sleep()
    handler = _cloud_genshin_handler(
        wallet_calls,
        [
            httpx.Response(429, headers={"Retry-After": "1"}),
            (100, 0),
            (100, 60),
        ],
    )
    provider = sf.cloud.CloudGenshinProvider(transport=httpx.MockTransport(handler))
    provider._sleep = sleep
    account = _cloud_genshin_account(sf)
    outcome = asyncio.run(
        provider.sign(
            sf.providers.ProviderContext(
                provider="cloud_genshin",
                account=account,
                target=provider.build_targets(account)[0],
            )
        )
    )
    result = outcome.results[0]
    assert result.status == sf.state.RESULT_SUCCESS
    assert result.reward == "新增 1 小时"
    assert wallet_calls[0] == 3
    # 429 按 Retry-After=1s 等待后重试，确认通知后等待 1s 复查钱包
    assert waits == [1.0, 1.0]


def test_cloud_genshin_rechecks_wallet_after_delay_when_no_gain(sf):
    wallet_calls = [0]
    waits, sleep = _recording_sleep()
    handler = _cloud_genshin_handler(
        wallet_calls,
        [
            (100, 0),
            (100, 0),
            (120, 0),
        ],
    )
    provider = sf.cloud.CloudGenshinProvider(transport=httpx.MockTransport(handler))
    provider._sleep = sleep
    account = _cloud_genshin_account(sf)
    outcome = asyncio.run(
        provider.sign(
            sf.providers.ProviderContext(
                provider="cloud_genshin",
                account=account,
                target=provider.build_targets(account)[0],
            )
        )
    )
    result = outcome.results[0]
    assert result.status == sf.state.RESULT_SUCCESS
    assert result.reward == "新增 20 分钟"
    assert wallet_calls[0] == 3
    assert waits[0] == 1.0
    assert len(waits) == 2 and 3.0 <= waits[1] <= 6.0


def test_cloud_genshin_rate_limit_exhausted_maps_to_retryable_platform_error(sf):
    wallet_calls = [0]
    waits, sleep = _recording_sleep()
    handler = httpx.MockTransport(
        _cloud_genshin_handler(
            wallet_calls, [httpx.Response(429, headers={"Retry-After": "1"})]
        )
    )
    provider = sf.cloud.CloudGenshinProvider(transport=handler)
    provider._sleep = sleep
    account = _cloud_genshin_account(sf)
    with pytest.raises(sf.state.SignError) as excinfo:
        asyncio.run(
            provider.sign(
                sf.providers.ProviderContext(
                    provider="cloud_genshin",
                    account=account,
                    target=provider.build_targets(account)[0],
                )
            )
        )
    # 限流重试耗尽映射成可重试的平台失败，不再占用验证码等待周期
    assert excinfo.value.code == sf.state.ERR_PLATFORM
    assert excinfo.value.retryable is True
    assert "限流" in str(excinfo.value) and "429" in str(excinfo.value)
    assert wallet_calls[0] == 3
    assert waits == [1.0, 1.0]


def test_kuro_rate_limit_retries_with_retry_after(sf):
    calls: list[httpx.Request] = []
    waits, sleep = _recording_sleep()

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "1"})
        return httpx.Response(200, json={"code": "200", "data": {}})

    provider = sf.kuro.KuroProvider(sleep=sleep)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await provider._request(
                client, "GET", "https://api.kurobbs.com/test", headers={"token": "t"}
            )

    payload = asyncio.run(run())
    assert payload["code"] == "200"
    assert len(calls) == 2
    assert waits == [1.0]


def test_kuro_rate_limit_exhausted_maps_to_retryable_platform_error(sf):
    calls: list[httpx.Request] = []
    waits, sleep = _recording_sleep()

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(429, headers={"Retry-After": "1"})

    provider = sf.kuro.KuroProvider(transport=httpx.MockTransport(handler), sleep=sleep)
    account = sf.accounts.AccountRecord(
        uid="u-kuro", name="库街区玩家", KuroToken="kuro-token-123"
    )
    ctx = sf.providers.ProviderContext(
        provider="kuro",
        account=account,
        target=provider.build_targets(account)[0],
    )
    with pytest.raises(sf.state.SignError) as excinfo:
        asyncio.run(provider.sign(ctx))
    assert excinfo.value.code == sf.state.ERR_PLATFORM
    assert excinfo.value.retryable is True
    assert "频率限制" in str(excinfo.value) and "429" in str(excinfo.value)
    assert len(calls) == 3
    assert waits == [1.0, 1.0]


def test_taygedo_rate_limit_retries_and_refreshes_ds(sf):
    calls: list[httpx.Request] = []
    waits, sleep = _recording_sleep()

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "1"})
        return httpx.Response(200, json={"code": 0, "data": {}})

    provider = sf.taygedo.TaygedoProvider(sleep=sleep)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await provider._send(
                client,
                "GET",
                "https://bbs-api.tajiduo.com/test",
                headers={"ds": "stale-ds", "uid": "10001"},
                timeout=5.0,
            )

    response = asyncio.run(run())
    assert response.status_code == 200
    assert len(calls) == 2
    assert waits == [1.0]
    assert calls[0].headers["ds"] == "stale-ds"
    assert calls[1].headers["ds"] and calls[1].headers["ds"] != "stale-ds"
    assert calls[1].headers["uid"] == "10001"


def test_taygedo_http_429_exhausted_reports_rate_limit(sf):
    calls: list[httpx.Request] = []
    waits, sleep = _recording_sleep()

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(429, headers={"Retry-After": "1"})

    provider = sf.taygedo.TaygedoProvider(sleep=sleep)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await provider._send(
                client,
                "POST",
                "https://bbs-api.tajiduo.com/test",
                headers={"authorization": "acc", "uid": "10001"},
                data={"a": "b"},
                timeout=5.0,
            )

    response = asyncio.run(run())
    assert response.status_code == 429
    assert len(calls) == 3
    assert waits == [1.0, 1.0]
    with pytest.raises(sf.taygedo._RateLimitError) as excinfo:
        sf.taygedo._read_json(response, "塔吉多测试")
    assert "频繁" in str(excinfo.value) and "429" in str(excinfo.value)


def test_cloud_genshin_api_sends_ua_and_falls_back_on_block(sf):
    wallet_calls = [0]
    seen: list[httpx.Request] = []
    base_handler = _cloud_genshin_handler(
        wallet_calls,
        [httpx.Response(403, text="<html>blocked by waf</html>"), (100, 60)],
    )

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return base_handler(request)

    provider = sf.cloud.CloudGenshinProvider(transport=httpx.MockTransport(handler))
    account = _cloud_genshin_account(sf)
    outcome = asyncio.run(
        provider.sign(
            sf.providers.ProviderContext(
                provider="cloud_genshin",
                account=account,
                target=provider.build_targets(account)[0],
            )
        )
    )
    assert outcome.results[0].status == sf.state.RESULT_SUCCESS
    primary_ua, fallback_ua = provider._api_user_agents()
    wallet_requests = [r for r in seen if r.url.path.endswith("/wallet/wallet/get")]
    assert len(wallet_requests) >= 2
    assert wallet_requests[0].headers["user-agent"] == primary_ua
    assert wallet_requests[0].headers.get("referer")
    assert wallet_requests[1].headers["user-agent"] == fallback_ua
    # 后续接口仍显式携带 UA，不再退回 httpx 默认 UA
    assert all(r.headers.get("user-agent") for r in seen)


def test_kuro_request_switches_ua_on_waf_page(sf):
    waits, sleep = _recording_sleep()
    provider = sf.kuro.KuroProvider(sleep=sleep)
    for template, primary, fallback in (
        (sf.kuro.BBS_HEADERS, sf.kuro.BBS_UA, sf.kuro.BBS_FALLBACK_UA),
        (sf.kuro.GAME_HEADERS, sf.kuro.GAME_USER_AGENT, sf.kuro.GAME_FALLBACK_USER_AGENT),
    ):
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            if len(calls) == 1:
                return httpx.Response(403, text="<html>blocked by waf</html>")
            return httpx.Response(200, json={"code": "200", "data": {}})

        async def run():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                return await provider._request(
                    client, "GET", "https://api.kurobbs.com/test", headers=dict(template)
                )

        payload = asyncio.run(run())
        assert payload["code"] == "200"
        assert len(calls) == 2
        assert calls[0].headers["user-agent"] == primary
        assert calls[1].headers["user-agent"] == fallback


def test_taygedo_ua_fallback_and_sms_headers(sf):
    calls: list[httpx.Request] = []
    provider = sf.taygedo.TaygedoProvider(sleep=_recording_sleep()[1])

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(403, text="<html>blocked by waf</html>")
        return httpx.Response(200, json={"code": 0, "data": {}})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await provider._send(
                client,
                "GET",
                "https://bbs-api.tajiduo.com/test",
                headers=sf.taygedo._native_headers("acc", "10001", "dev-1"),
                timeout=5.0,
            )

    response = asyncio.run(run())
    assert response.status_code == 200
    assert len(calls) == 2
    assert calls[0].headers["user-agent"] == sf.taygedo.APP_USER_AGENT
    assert calls[1].headers["user-agent"] == sf.taygedo.APP_FALLBACK_USER_AGENT
    assert provider._sms_headers()["user-agent"] == sf.taygedo.APP_USER_AGENT


# ── 森空岛 / 明日方舟：HTTP 429 限流退避（不误切 UA 档案） ─────────────────────


def _skland_credential() -> dict[str, str]:
    return {"oauthToken": "", "token": "sign-token-1", "cred": "cred-1", "userId": "123"}


def test_skland_signed_request_rate_limit_retries_without_switching_ua(sf):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "HEAD":
            return httpx.Response(200, headers={"Date": "Thu, 31 Dec 2026 01:00:00 GMT"})
        seen.append(request)
        if len(seen) == 1:
            return httpx.Response(
                429,
                json={"code": 429, "message": "Too Many Requests"},
                headers={"Retry-After": "1"},
            )
        return httpx.Response(200, json={"code": 0, "data": {"awards": []}})

    waits, sleep = _recording_sleep()

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await sf.skland._signed_request(
                client,
                "POST",
                sf.skland.ARKNIGHTS_SIGN_URL,
                _skland_credential(),
                "Bdev",
                body={"gameId": "1", "uid": "123"},
                allow_already=True,
                sleep=sleep,
            )

    payload = asyncio.run(run())
    assert payload["code"] == 0
    assert len(seen) == 2
    assert waits == [1.0]
    primary_ua = sf.skland.SIGNED_PROFILES[0]["user_agent"]
    assert all(req.headers["user-agent"] == primary_ua for req in seen)


def test_skland_signed_request_rate_limit_exhausted_reports_limit(sf):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "HEAD":
            return httpx.Response(200, headers={"Date": "Thu, 31 Dec 2026 01:00:00 GMT"})
        seen.append(request)
        return httpx.Response(429, headers={"Retry-After": "1"})

    waits, sleep = _recording_sleep()

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            await sf.skland._signed_request(
                client,
                "POST",
                sf.skland.ARKNIGHTS_SIGN_URL,
                _skland_credential(),
                "Bdev",
                body={"gameId": "1", "uid": "123"},
                allow_already=True,
                sleep=sleep,
            )

    with pytest.raises(ValueError) as excinfo:
        asyncio.run(run())
    assert "限流" in str(excinfo.value) and "429" in str(excinfo.value)
    assert len(seen) == 3
    assert waits == [1.0, 1.0]
    primary_ua = sf.skland.SIGNED_PROFILES[0]["user_agent"]
    assert all(req.headers["user-agent"] == primary_ua for req in seen)


def test_skland_refresh_rate_limit_retries_then_succeeds(sf):
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "1"})
        return httpx.Response(200, json={"code": 0, "data": {"token": "new-token"}})

    waits, sleep = _recording_sleep()

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await sf.skland._refresh_sign_token(
                client, "cred-1", 10.0, sleep=sleep
            )

    _response, data = asyncio.run(run())
    assert data["data"]["token"] == "new-token"
    assert len(calls) == 2
    assert waits == [1.0]
    assert calls[0].headers["cred"] == "cred-1"
    assert calls[0].headers["user-agent"] == calls[1].headers["user-agent"]


def test_skland_refresh_rate_limit_exhausted_reports_limit(sf):
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(429, headers={"Retry-After": "1"})

    waits, sleep = _recording_sleep()

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            await sf.skland._refresh_sign_token(client, "cred-1", 10.0, sleep=sleep)

    with pytest.raises(ValueError) as excinfo:
        asyncio.run(run())
    assert "限流" in str(excinfo.value) and "429" in str(excinfo.value)
    assert len(calls) == 3
    assert waits == [1.0, 1.0]
    assert calls[0].headers["user-agent"] == calls[1].headers["user-agent"]


def test_skland_grant_rate_limit_retries_without_ua_switch(sf):
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "1"})
        return httpx.Response(200, json={"status": 0, "data": {"code": "grant-1"}})

    waits, sleep = _recording_sleep()

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await sf.skland._grant_code(
                client, "oauth-token", "Bdev", sleep=sleep
            )

    assert asyncio.run(run()) == "grant-1"
    assert len(calls) == 2
    assert waits == [1.0]
    assert calls[0].headers["user-agent"] == calls[1].headers["user-agent"]


# ── 评审修复回归：限流语义、云钱包入账、短信防重发、签名刷新、凭据恢复状态机 ──


def test_cloud_genshin_counts_initial_send_freetime(sf):
    wallet_calls = [0]
    waits, sleep = _recording_sleep()
    handler = _cloud_genshin_handler(wallet_calls, [(115, 15), (115, 0)])
    provider = sf.cloud.CloudGenshinProvider(transport=httpx.MockTransport(handler))
    provider._sleep = sleep
    account = _cloud_genshin_account(sf)
    outcome = asyncio.run(
        provider.sign(
            sf.providers.ProviderContext(
                provider="cloud_genshin",
                account=account,
                target=provider.build_targets(account)[0],
            )
        )
    )
    result = outcome.results[0]
    # 首次查钱包就已带 send_freetime=15，后续查询归零也不能漏判成本次已发放
    assert result.status == sf.state.RESULT_SUCCESS
    assert result.reward == "新增 15 分钟"
    assert wallet_calls[0] == 2
    assert waits == [1.0]


def test_cloud_genshin_caps_gained_minutes_at_wallet_limit(sf):
    wallet_calls = [0]
    waits, sleep = _recording_sleep()
    handler = _cloud_genshin_handler(wallet_calls, [(590, 0), (600, 15)])
    provider = sf.cloud.CloudGenshinProvider(transport=httpx.MockTransport(handler))
    provider._sleep = sleep
    account = _cloud_genshin_account(sf)
    outcome = asyncio.run(
        provider.sign(
            sf.providers.ProviderContext(
                provider="cloud_genshin",
                account=account,
                target=provider.build_targets(account)[0],
            )
        )
    )
    result = outcome.results[0]
    # 600 分钟封顶：实际从 590 到 600 只入账 10 分钟，不能按 send_freetime=15 虚报
    assert result.status == sf.state.RESULT_SUCCESS
    assert result.reward == "新增 10 分钟"
    assert wallet_calls[0] == 2
    assert waits == [1.0]


def test_kuro_sms_send_does_not_retry_with_fallback_ua_on_5xx(sf):
    calls: list[httpx.Request] = []
    provider = sf.kuro.KuroProvider(
        transport=httpx.MockTransport(
            lambda request: (calls.append(request), httpx.Response(504, text="<html>gateway</html>"))[1]
        )
    )
    verification = {
        "captcha_id": sf.kuro.KURO_CAPTCHA_ID,
        "lot_number": "lot-1",
        "pass_token": "pass-1",
        "gen_time": "1700000000",
        "captcha_output": "out-1",
    }
    with pytest.raises(ValueError):
        asyncio.run(
            provider.send_login_sms("13800138000", verification, "dev1", "dist1")
        )
    # 非幂等发送接口收到 5xx/空响应时不能自动切 UA 再 POST 一次，避免重复发短信
    assert len(calls) == 1


def test_taygedo_sms_send_does_not_retry_with_fallback_ua_on_5xx(sf):
    calls: list[httpx.Request] = []
    provider = sf.taygedo.TaygedoProvider(
        transport=httpx.MockTransport(
            lambda request: (calls.append(request), httpx.Response(504, text="<html>gateway</html>"))[1]
        ),
        sleep=lambda _seconds: None,
    )
    with pytest.raises(ValueError):
        asyncio.run(provider.send_login_sms("13800138000", "device-1"))
    assert len(calls) == 1


def test_taygedo_ua_fallback_refreshes_ds_and_signature(sf):
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(403, text="<html>blocked by waf</html>")
        return httpx.Response(200, json={"code": 0, "data": {}})

    provider = sf.taygedo.TaygedoProvider(sleep=lambda _seconds: None)
    tg = sf.taygedo

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await provider._send(
                client,
                "POST",
                "https://bbs-api.tajiduo.com/test",
                headers={"ds": "stale-ds", "user-agent": tg.APP_USER_AGENT},
                data={"t": "1", "sign": "old-sign", "foo": "bar"},
                resign=tg._resign_laohu_sms,
                timeout=5.0,
            )

    response = asyncio.run(run())
    assert response.status_code == 200
    assert len(calls) == 2
    assert calls[0].headers["ds"] == "stale-ds"
    assert calls[1].headers["user-agent"] == tg.APP_FALLBACK_USER_AGENT
    assert calls[1].headers["ds"] != "stale-ds"
    form = parse_qs(calls[1].content.decode("utf-8"))
    assert form["t"][0] != "1"
    payload = {key: value[0] for key, value in form.items() if key != "sign"}
    assert form["sign"][0] == tg._laohu_sms_sign(payload)
    cloud = tg._resign_cloud_params({"t": "1", "sign": "old", "appId": "10597"})
    cloud_payload = {key: value for key, value in cloud.items() if key != "sign"}
    assert cloud["t"] != "1"
    assert cloud["sign"] == tg._md5_join(cloud_payload, tg.CLOUD_APP_KEY)


def test_skland_sign_reissues_cred_after_refresh_then_10002(sf, monkeypatch):
    events: list[str] = []
    binding_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal binding_calls
        path = request.url.path
        if request.method == "HEAD":
            return httpx.Response(200, headers={"Date": "Thu, 31 Dec 2026 01:00:00 GMT"})
        if path == "/api/v1/auth/refresh":
            events.append("refresh")
            return httpx.Response(
                200, json={"code": 0, "message": "OK", "data": {"token": "refreshed-token"}}
            )
        if path == "/user/oauth2/v2/grant":
            events.append("grant")
            return httpx.Response(200, json={"status": 0, "data": {"code": "grant-1"}})
        if path == "/web/v1/user/auth/generate_cred_by_code":
            events.append("cred_by_code")
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {"token": "fresh-token", "cred": "fresh-cred", "userId": "uid-1"},
                },
            )
        if path == "/api/v1/game/player/binding":
            binding_calls += 1
            if binding_calls == 1:
                return httpx.Response(
                    200, json={"code": 10000, "message": "请求异常", "data": None}
                )
            if binding_calls == 2:
                # 续期成功后上游改口报 10002：仍应继续用 OAuth Token 重签 cred 一次
                return httpx.Response(
                    200, json={"code": 10002, "message": "请重新登录", "data": None}
                )
            assert request.headers.get("cred") == "fresh-cred"
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "list": [
                            {
                                "appCode": "arknights",
                                "bindingList": [
                                    {"uid": "123", "gameId": "1", "nickName": "博士"}
                                ],
                            }
                        ]
                    },
                },
            )
        if path == "/api/v1/game/attendance":
            assert request.headers.get("cred") == "fresh-cred"
            return httpx.Response(200, json={"code": 0, "data": {"awards": []}})
        return httpx.Response(404)

    provider, ctx, updates = _skland_sign_harness(sf, monkeypatch, handler)
    outcome = asyncio.run(provider.sign(ctx))
    assert outcome.results[0].status == sf.state.RESULT_SUCCESS
    assert events == ["refresh", "grant", "cred_by_code"]
    assert binding_calls == 3
    assert updates and json.loads(updates[0][1])["cred"] == "fresh-cred"


def test_skland_device_fingerprint_rate_limit_does_not_switch_browser_ua(
    sf, monkeypatch
):
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        # 冷却时间大于上限，_send_with_rate_limit 不实际等待直接返回最后一次 429
        return httpx.Response(429, headers={"Retry-After": "60"})

    monkeypatch.setattr(sf.skland, "_device_cache", None)
    monkeypatch.setattr(sf.skland, "_device_lock", None)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await sf.skland._device_id(client, force=True)

    with pytest.raises(sf.skland._RateLimitError) as excinfo:
        asyncio.run(run())
    assert "限流" in str(excinfo.value) and "429" in str(excinfo.value)
    # 429 是限流而非设备指纹解析失败，不能切换下一个浏览器 UA 重试
    assert len(calls) == 1


def test_skland_sms_send_does_not_retry_with_fallback_ua_on_5xx(sf, monkeypatch):
    calls: list[httpx.Request] = []

    async def fake_device(_client):
        return "Bdevice-skland"

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(504, text="<html>gateway timeout</html>")

    monkeypatch.setattr(sf.skland, "_device_id", fake_device)
    provider = sf.skland.SklandProvider(transport=httpx.MockTransport(handler))
    with pytest.raises(ValueError):
        asyncio.run(provider.send_login_sms("13800138000", "device-1"))
    assert len(calls) == 1


@pytest.mark.parametrize(
    "rate_limit_response",
    [
        httpx.Response(
            429,
            headers={"Retry-After": "1"},
            json={"retcode": -1, "message": "too many requests"},
        ),
        httpx.Response(
            429,
            headers={"Retry-After": "1"},
            text="<html>too many requests</html>",
        ),
    ],
    ids=["json-429", "html-429"],
)
def test_cloud_genshin_web_login_rate_limit_retries_then_succeeds(
    sf, rate_limit_response
):
    web_login_calls = 0
    wallet_calls = [0]
    waits, sleep = _recording_sleep()

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal web_login_calls
        path = request.url.path
        if path.endswith("/combo/granter/login/webLogin"):
            web_login_calls += 1
            if web_login_calls == 1:
                return rate_limit_response
            return httpx.Response(
                200,
                json={
                    "retcode": 0,
                    "data": {"combo_token": "ct-cookie", "open_id": "open-cookie"},
                },
            )
        if path.endswith("/wallet/wallet/get"):
            wallet_calls[0] += 1
            return _wallet_response(100 if wallet_calls[0] == 1 else 160, 0)
        if path.endswith("/gamer/api/listNotifications"):
            return httpx.Response(
                200, json={"retcode": 0, "message": "OK", "data": {"list": []}}
            )
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    provider = sf.cloud.CloudGenshinProvider(transport=httpx.MockTransport(handler))
    provider._sleep = sleep
    account = sf.accounts.AccountRecord(
        uid="u-cloud-cookie",
        name="云玩家",
        MiyousheToken="cookie_token=abc; ltuid=42",
    )
    outcome = asyncio.run(
        provider.sign(
            sf.providers.ProviderContext(
                provider="cloud_genshin",
                account=account,
                target=provider.build_targets(account)[0],
            )
        )
    )
    result = outcome.results[0]
    assert result.status == sf.state.RESULT_SUCCESS
    assert result.reward == "新增 1 小时"
    assert web_login_calls == 2
    assert waits == [1.0]


@pytest.mark.parametrize(
    "rate_limit_response",
    [
        httpx.Response(
            429,
            headers={"Retry-After": "1"},
            json={"retcode": -1, "message": "too many requests"},
        ),
        httpx.Response(
            429,
            headers={"Retry-After": "1"},
            text="<html>too many requests</html>",
        ),
    ],
    ids=["json-429", "html-429"],
)
def test_cloud_genshin_web_login_rate_limit_exhausted_is_retryable_platform_error(
    sf, rate_limit_response
):
    web_login_calls = 0
    waits, sleep = _recording_sleep()

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal web_login_calls
        web_login_calls += 1
        return rate_limit_response

    provider = sf.cloud.CloudGenshinProvider(transport=httpx.MockTransport(handler))
    provider._sleep = sleep
    account = sf.accounts.AccountRecord(
        uid="u-cloud-cookie-limit",
        name="云玩家",
        MiyousheToken="cookie_token=abc; ltuid=42",
    )
    with pytest.raises(sf.state.SignError) as excinfo:
        asyncio.run(
            provider.sign(
                sf.providers.ProviderContext(
                    provider="cloud_genshin",
                    account=account,
                    target=provider.build_targets(account)[0],
                )
            )
        )
    assert excinfo.value.code == sf.state.ERR_PLATFORM
    assert excinfo.value.retryable is True
    assert "限流" in str(excinfo.value) and "429" in str(excinfo.value)
    assert web_login_calls == 3
    assert waits == [1.0, 1.0]


@pytest.mark.parametrize(
    "error_response",
    [
        httpx.Response(500, text="<html>internal server error</html>"),
        httpx.Response(200, text="<html>maintenance</html>"),
        httpx.Response(200, text=""),
    ],
    ids=["500-html", "200-html", "200-empty"],
)
def test_cloud_genshin_server_or_non_json_response_is_retryable_platform_error(
    sf, error_response
):
    wallet_calls = [0]
    seen: list[httpx.Request] = []
    base_handler = _cloud_genshin_handler(wallet_calls, [error_response])

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return base_handler(request)

    provider = sf.cloud.CloudGenshinProvider(transport=httpx.MockTransport(handler))
    account = _cloud_genshin_account(sf)
    with pytest.raises(sf.state.SignError) as excinfo:
        asyncio.run(
            provider.sign(
                sf.providers.ProviderContext(
                    provider="cloud_genshin",
                    account=account,
                    target=provider.build_targets(account)[0],
                )
            )
        )
    # 瞬时 5xx/空响应/非风控非 JSON 响应应为可重试平台错误，不能占用次日验证码等待周期
    assert excinfo.value.code == sf.state.ERR_PLATFORM
    assert excinfo.value.retryable is True
    assert excinfo.value.code != sf.state.ERR_CAPTCHA
    wallet_requests = [r for r in seen if r.url.path.endswith("/wallet/wallet/get")]
    assert len(wallet_requests) == 2
    assert (
        wallet_requests[0].headers.get("user-agent")
        != wallet_requests[1].headers.get("user-agent")
    )


def test_skland_sign_cred_only_refresh_rate_limit_is_retryable_platform_error(
    sf, monkeypatch
):
    paths: list[str] = []

    async def fake_device_id(_client, *, force=False):
        return "Bdevice-skland"

    monkeypatch.setattr(sf.skland, "_device_id", fake_device_id)

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        paths.append(path)
        if request.method == "HEAD":
            return httpx.Response(
                200, headers={"Date": "Thu, 31 Dec 2026 01:00:00 GMT"}
            )
        if path == "/api/v1/game/player/binding":
            return httpx.Response(
                200, json={"code": 10000, "message": "请求异常", "data": None}
            )
        if path == "/api/v1/auth/refresh":
            return httpx.Response(429, headers={"Retry-After": "60"})
        if path == "/user/oauth2/v2/grant":
            raise AssertionError("cred-only 凭据不应尝试 OAuth 重签")
        return httpx.Response(404)

    provider = sf.skland.SklandProvider(
        transport=httpx.MockTransport(handler), sleep=lambda _seconds: None
    )
    account = sf.accounts.AccountRecord(
        uid="u-skland-cred-only",
        name="Vicky718",
        SklandToken=json.dumps(
            {"cred": "cred-1", "token": "old-sign-token", "userId": "uid-1"}
        ),
        game_switches={"skland:endfield": False},
    )
    ctx = sf.providers.ProviderContext(
        provider="skland",
        account=account,
        target=provider.build_targets(account)[0],
    )
    with pytest.raises(sf.state.SignError) as excinfo:
        asyncio.run(provider.sign(ctx))
    assert excinfo.value.code == sf.state.ERR_PLATFORM
    assert excinfo.value.retryable is True
    assert "限流" in str(excinfo.value) and "429" in str(excinfo.value)
    assert paths.count("/api/v1/game/player/binding") == 1
    assert paths.count("/api/v1/auth/refresh") == 1
    assert "/user/oauth2/v2/grant" not in paths