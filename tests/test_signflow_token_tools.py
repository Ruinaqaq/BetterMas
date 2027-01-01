"""SignFlow 凭据状态盘点、手动刷新与塔吉多账密登录测试。"""

from __future__ import annotations

import asyncio
import importlib
import importlib.util
import json
import sys
import types
from pathlib import Path

import httpx
import pytest

SRC_DIR = Path(__file__).resolve().parents[1] / "src" / "bettermas" / "signflow"


@pytest.fixture(scope="module")
def sf():
    package_name = "_bettermas_signflow_tokens_testpkg"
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
    modules.accounts = importlib.import_module(f"{package_name}.accounts")
    modules.service = importlib.import_module(f"{package_name}.service")
    modules.engine = importlib.import_module(f"{package_name}.engine")
    modules.token_tools = importlib.import_module(f"{package_name}.token_tools")
    modules.taygedo = importlib.import_module(f"{package_name}.providers.taygedo")
    modules.skland = importlib.import_module(f"{package_name}.providers.skland")
    modules.miyoushe = importlib.import_module(f"{package_name}.providers.miyoushe")
    yield modules
    for name in [n for n in list(sys.modules) if n.startswith(package_name)]:
        sys.modules.pop(name, None)


class _FakeCodec:
    def protect(self, value: str) -> str:
        return f"enc:{value}"

    def reveal(self, value: str) -> str:
        return value[4:] if value.startswith("enc:") else value

    def is_protected(self, value: str) -> bool:
        return value.startswith("enc:")


VALID_SKLAND = json.dumps(
    {"oauthToken": "oauth-" + "a" * 40, "token": "tok-" + "b" * 40, "cred": "cred-" + "c" * 40}
)
VALID_MIYOUSHE = "cookie_token=ck123; stoken=v2_abcdef; mid=mid123; stuid=10001"
VALID_CLOUD_GENSHIN = "combo_" + "x" * 32
VALID_KURO = json.dumps({"token": "kurotoken123456", "devCode": "dev1", "distinctId": "dis1"})
VALID_TAYGEDO = json.dumps(
    {
        "accessToken": "access-1",
        "refreshToken": "refresh-1",
        "uid": "777",
        "deviceId": "device-1",
        "gameId": "1289",
    }
)


def test_token_item_validates_each_platform(sf):
    tools = sf.token_tools
    skland = tools.token_item("SklandToken", VALID_SKLAND)
    assert skland["valid"] is True and skland["refreshable"] is True
    assert skland["platform"] == "skland" and skland["platformLabel"] == "森空岛"

    miyoushe = tools.token_item("MiyousheToken", VALID_MIYOUSHE)
    assert miyoushe["valid"] is True and miyoushe["refreshable"] is True

    cloud = tools.token_item("CloudGenshinToken", VALID_CLOUD_GENSHIN)
    assert cloud["valid"] is True and cloud["refreshable"] is False
    assert "暂不支持自动刷新" in cloud["refreshHint"]

    kuro = tools.token_item("KuroToken", VALID_KURO)
    assert kuro["valid"] is True and kuro["refreshable"] is False

    taygedo = tools.token_item("TaygedoToken", VALID_TAYGEDO)
    assert taygedo["valid"] is True and taygedo["refreshable"] is True

    empty = tools.token_item("KuroToken", "")
    assert empty["configured"] is False and empty["valid"] is False
    assert empty["message"] == "尚未配置"


def test_token_item_reports_specific_problems(sf):
    tools = sf.token_tools
    skland = tools.token_item(
        "SklandToken", json.dumps({"oauthToken": "only-oauth", "cred": "cred-only"})
    )
    assert skland["valid"] is False
    assert skland["refreshable"] is False
    assert "必须同时包含 cred 和 token" in skland["message"]

    skland_oauth_only = tools.token_item("SklandToken", "plain-oauth-token")
    assert skland_oauth_only["valid"] is True
    assert skland_oauth_only["refreshable"] is True

    miyoushe = tools.token_item("MiyousheToken", "stoken=v2_abc; stuid=10001")
    assert miyoushe["valid"] is False
    assert miyoushe["refreshable"] is False
    assert "缺少 mid" in miyoushe["message"]

    miyoushe_no_uid = tools.token_item("MiyousheToken", "cookie_token=ck; stuid=")
    assert miyoushe_no_uid["valid"] is False
    assert miyoushe_no_uid["refreshable"] is False
    assert "缺少 UID" in miyoushe_no_uid["message"]

    kuro = tools.token_item("KuroToken", "{broken")
    assert kuro["valid"] is False
    assert kuro["refreshable"] is False

    taygedo_cloud_only = tools.token_item(
        "TaygedoToken", json.dumps({"cloudToken": "c1", "cloudUserId": "u1"})
    )
    assert taygedo_cloud_only["valid"] is True
    assert taygedo_cloud_only["refreshable"] is False
    assert "refreshToken" in taygedo_cloud_only["refreshHint"]

    taygedo_half_cloud = tools.token_item(
        "TaygedoToken", json.dumps({"refreshToken": "r", "cloudToken": "c1"})
    )
    assert taygedo_half_cloud["valid"] is False
    assert taygedo_half_cloud["refreshable"] is False
    assert "cloudUserId" in taygedo_half_cloud["message"]


def test_validate_manual_tokens_accepts_valid_credentials(sf):
    tools = sf.token_tools
    result = tools.validate_manual_tokens(
        {
            "SklandToken": VALID_SKLAND,
            "MiyousheToken": VALID_MIYOUSHE,
            "CloudGenshinToken": VALID_CLOUD_GENSHIN,
            "KuroToken": VALID_KURO,
            "TaygedoToken": VALID_TAYGEDO,
        }
    )
    assert result["valid"] is True
    assert set(result["items"]) == {
        "SklandToken",
        "MiyousheToken",
        "CloudGenshinToken",
        "KuroToken",
        "TaygedoToken",
    }
    assert all(item["valid"] is True for item in result["items"].values())
    assert tools.validate_manual_tokens({}) == {"items": {}, "valid": True}
    assert tools.validate_manual_tokens({"SklandToken": "  ", "Unknown": "1234"}) == {
        "items": {},
        "valid": True,
    }


def test_validate_manual_tokens_rejects_fake_and_short_credentials(sf):
    tools = sf.token_tools
    fields = (
        "SklandToken",
        "MiyousheToken",
        "CloudGenshinToken",
        "KuroToken",
        "TaygedoToken",
    )
    result = tools.validate_manual_tokens({field: "1234" for field in fields})
    assert result["valid"] is False
    for field in fields:
        item = result["items"][field]
        assert item["valid"] is False
        assert item["refreshable"] is False
        assert "长度过短" in item["message"]


def test_validate_manual_tokens_checks_components_and_formats(sf):
    tools = sf.token_tools
    assert tools.validate_manual_token("SklandToken", json.dumps({"oauthToken": "x"}))[
        "valid"
    ] is False
    assert tools.validate_manual_token("KuroToken", '{"token":"1234"}')["valid"] is False
    assert tools.validate_manual_token(
        "TaygedoToken", json.dumps({"refreshToken": "1234", "uid": "777"})
    )["valid"] is False
    assert tools.validate_manual_token("MiyousheToken", "stoken=v2_abcdef; stuid=10001")[
        "valid"
    ] is False
    with pytest.raises(ValueError):
        tools.validate_manual_token("UnknownToken", "12345678")


def test_service_validate_credentials_uses_manual_validation(sf, tmp_path):
    service = sf.service.SignFlowService(tmp_path, codec=_FakeCodec())
    result = service.validate_credentials({"SklandToken": "1234"})
    assert result["valid"] is False
    assert result["items"]["SklandToken"]["message"]
    assert service.validate_credentials({"KuroToken": VALID_KURO})["valid"] is True


def test_account_credential_status_summary(sf):
    record = sf.accounts.AccountRecord(
        uid="u1",
        name="账号一",
        SklandToken=VALID_SKLAND,
        KuroToken="{broken",
    )
    status = sf.token_tools.account_credential_status(record)
    assert status["uid"] == "u1" and status["name"] == "账号一"
    assert len(status["items"]) == 5
    assert status["summary"] == {
        "configured": 2,
        "valid": 1,
        "invalid": 1,
        "refreshable": 1,
    }
    by_field = {item["field"]: item for item in status["items"]}
    assert by_field["MiyousheToken"]["configured"] is False
    assert by_field["KuroToken"]["valid"] is False
    assert by_field["KuroToken"]["refreshable"] is False


def test_summarize_refresh_result_distinguishes_tones(sf):
    summarize = sf.token_tools.summarize_refresh_result

    only_ok = summarize(
        [{"platformLabel": "森空岛", "refreshed": True, "changed": True, "message": "凭据已更新"}]
    )
    assert only_ok["tone"] == "ok" and only_ok["message"] == "已更新 1 项凭据"
    assert (only_ok["total"], only_ok["changed"], only_ok["failed"]) == (1, 1, 0)

    unchanged = summarize(
        [{"platformLabel": "森空岛", "refreshed": True, "changed": False, "message": "凭据仍然有效"}]
    )
    assert unchanged["tone"] == "ok"
    assert unchanged["message"] == "凭据仍然有效，无需更新"
    assert unchanged["unchanged"] == 1

    partial = summarize(
        [
            {"platformLabel": "森空岛", "refreshed": True, "changed": True, "message": "凭据已更新"},
            {"platformLabel": "米游社", "refreshed": False, "changed": False, "message": "刷新令牌已过期"},
        ]
    )
    assert partial["tone"] == "warn"
    assert partial["message"] == "已更新 1 项凭据，另有 1 项失败：米游社：刷新令牌已过期"
    assert (partial["changed"], partial["failed"]) == (1, 1)

    failed = summarize(
        [
            {"platformLabel": "米游社", "refreshed": False, "changed": False, "message": "刷新令牌已过期"},
            {"platformLabel": "塔吉多", "refreshed": False, "changed": False, "message": ""},
        ]
    )
    assert failed["tone"] == "fail"
    assert failed["message"] == "米游社：刷新令牌已过期；塔吉多：刷新失败"
    assert (failed["changed"], failed["failed"]) == (0, 2)


def test_refresh_field_rejects_unsupported_and_unknown(sf):
    tools = sf.token_tools
    with pytest.raises(ValueError) as kuro_error:
        asyncio.run(tools.refresh_field("KuroToken", VALID_KURO))
    assert "暂不支持自动刷新" in str(kuro_error.value)

    with pytest.raises(ValueError) as cloud_error:
        asyncio.run(tools.refresh_field("CloudGenshinToken", VALID_CLOUD_GENSHIN))
    assert "云原神" in str(cloud_error.value)

    with pytest.raises(ValueError) as unknown_error:
        asyncio.run(tools.refresh_field("UnknownToken", "x"))
    assert "未知的凭据字段" in str(unknown_error.value)


def test_laohu_password_params_are_signed_and_encrypted(sf):
    tools = sf.token_tools
    taygedo = sf.taygedo
    data = tools._laohu_password_params("dev-1", "13800138000", "s3cret-pass")
    assert data["username"] != "13800138000"
    assert data["password"] != "s3cret-pass"
    assert data["username"] == taygedo._aes_base64_encode("13800138000")
    assert data["appId"] == "10550"
    assert data["deviceId"] == "dev-1"
    expected_sign = taygedo._md5_join(
        {k: v for k, v in data.items() if k != "sign"}, taygedo.LAOHU_SMS_SECRET
    )
    assert data["sign"] == expected_sign


def test_login_taygedo_with_password_validates_inputs(sf):
    tools = sf.token_tools
    with pytest.raises(ValueError) as phone_error:
        asyncio.run(tools.login_taygedo_with_password("  ", "password"))
    assert "账号" in str(phone_error.value)

    with pytest.raises(ValueError) as password_error:
        asyncio.run(tools.login_taygedo_with_password("13800138000", ""))
    assert "密码" in str(password_error.value)


def test_login_taygedo_with_password_full_flow(sf, monkeypatch):
    tools = sf.token_tools
    taygedo = sf.taygedo
    seen: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        if request.url.host == "user.laohu.com":
            body = request.content.decode("utf-8")
            assert "username=" in body and "password=" in body and "sign=" in body
            assert "13800138000" not in body
            return httpx.Response(
                200, json={"code": 0, "msg": "success", "result": {"token": "laohu-token", "userId": "9001"}}
            )
        if request.url.path == "/usercenter/api/login":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "accessToken": "new-access",
                        "refreshToken": "new-refresh",
                        "uid": "777",
                    },
                },
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(taygedo, "_make_ds", lambda: "ds-stub")

    token = asyncio.run(
        tools.login_taygedo_with_password(
            "13800138000",
            "s3cret-pass",
            existing_raw=json.dumps({"gameId": "1256", "deviceId": ""}),
            device_id="",
            transport=transport,
        )
    )
    credential = json.loads(token)
    assert credential["accessToken"] == "new-access"
    assert credential["refreshToken"] == "new-refresh"
    assert credential["uid"] == "777"
    assert credential["gameId"] == "1256"
    assert credential["cloudToken"] == "laohu-token"
    assert credential["cloudUserId"] == "9001"
    assert credential["deviceId"] == taygedo._stable_device("13800138000")
    assert ("POST", "/openApi/secureLogin") in seen
    assert ("POST", "/usercenter/api/login") in seen


def test_login_taygedo_password_reports_upstream_message(sf, monkeypatch):
    tools = sf.token_tools
    taygedo = sf.taygedo

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": 101, "msg": "账号或密码错误", "result": {}})

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(taygedo, "_make_ds", lambda: "ds-stub")
    with pytest.raises(ValueError) as error:
        asyncio.run(
            tools.login_taygedo_with_password("13800138000", "wrong", transport=transport)
        )
    assert "账号或密码错误" in str(error.value)
    assert "13800138000" not in str(error.value)


def test_service_refresh_credentials_updates_token_and_resets_targets(sf, tmp_path, monkeypatch):
    service = sf.service.SignFlowService(tmp_path, codec=_FakeCodec())
    service.accounts.upsert(
        sf.accounts.AccountRecord(
            uid="u1",
            name="账号一",
            SklandToken=VALID_SKLAND,
            KuroToken=VALID_KURO,
        ),
        persist=False,
    )
    calls: list[tuple[str, str]] = []

    async def fake_refresh(field, raw, *, transport=None, proxy=None):
        calls.append((field, raw))
        if field == "SklandToken":
            return json.dumps({"oauthToken": "oauth-new", "token": "tok-new", "cred": "cred-new"})
        raise ValueError("库街区凭据暂不支持自动刷新，请在帐号管理中使用短信登录重新获取")

    monkeypatch.setattr(sf.token_tools, "refresh_field", fake_refresh)
    result = asyncio.run(service.refresh_credentials("u1"))
    by_field = {item["field"]: item for item in result["items"]}
    assert by_field["SklandToken"]["refreshed"] is True
    assert by_field["SklandToken"]["changed"] is True
    assert by_field["SklandToken"]["message"] == "凭据已更新"
    # 库街区不在可刷新集合里：默认只刷可刷新字段，不尝试请求
    assert [field for field, _ in calls] == ["SklandToken"]
    saved = json.loads(service.accounts.get("u1").token("SklandToken"))
    assert saved["token"] == "tok-new" and saved["cred"] == "cred-new"

    # 显式请求不支持的字段：返回可读失败信息，不影响其余字段
    result2 = asyncio.run(service.refresh_credentials("u1", ["KuroToken"]))
    item = result2["items"][0]
    assert item["refreshed"] is False
    assert "暂不支持自动刷新" in item["message"]


def test_service_refresh_credentials_conflict_keeps_new_value(sf, tmp_path, monkeypatch):
    service = sf.service.SignFlowService(tmp_path, codec=_FakeCodec())
    original = VALID_TAYGEDO
    service.accounts.upsert(
        sf.accounts.AccountRecord(uid="u1", name="账号一", TaygedoToken=original),
        persist=False,
    )

    async def racing_refresh(field, raw, *, transport=None, proxy=None):
        # 模拟刷新请求进行期间，账号凭据被另一路登录写回
        changed = json.dumps({"accessToken": "other", "refreshToken": "other-r", "uid": "777"})
        service.accounts.update_token_if_unchanged("u1", field, raw, changed)
        return json.dumps({"accessToken": "refreshed", "refreshToken": "refreshed-r", "uid": "777"})

    monkeypatch.setattr(sf.token_tools, "refresh_field", racing_refresh)
    result = asyncio.run(service.refresh_credentials("u1", ["TaygedoToken"]))
    item = result["items"][0]
    assert item["refreshed"] is False and item["changed"] is False
    assert "已被修改" in item["message"]
    assert json.loads(service.accounts.get("u1").token("TaygedoToken"))["accessToken"] == "other"


def test_service_refresh_credentials_errors(sf, tmp_path, monkeypatch):
    service = sf.service.SignFlowService(tmp_path, codec=_FakeCodec())
    service.accounts.upsert(
        sf.accounts.AccountRecord(uid="u1", name="账号一", SklandToken=VALID_SKLAND),
        persist=False,
    )
    with pytest.raises(KeyError):
        asyncio.run(service.refresh_credentials("missing"))
    with pytest.raises(ValueError) as unknown:
        asyncio.run(service.refresh_credentials("u1", ["Bogus"]))
    assert "未知的凭据字段" in str(unknown.value)

    async def failing_refresh(field, raw, *, transport=None, proxy=None):
        raise ValueError("刷新凭据已过期，请重新登录")

    monkeypatch.setattr(sf.token_tools, "refresh_field", failing_refresh)
    result = asyncio.run(service.refresh_credentials("u1"))
    assert result["items"][0]["message"] == "刷新凭据已过期，请重新登录"
    assert service.accounts.get("u1").token("SklandToken") == VALID_SKLAND

    async def crashing_refresh(field, raw, *, transport=None, proxy=None):
        raise RuntimeError("boom")

    monkeypatch.setattr(sf.token_tools, "refresh_field", crashing_refresh)
    result = asyncio.run(service.refresh_credentials("u1"))
    item = result["items"][0]
    assert item["refreshed"] is False
    assert "boom" not in item["message"]
    assert "请稍后重试" in item["message"]


def test_service_snapshot_exposes_credential_status(sf, tmp_path):
    service = sf.service.SignFlowService(tmp_path, codec=_FakeCodec())
    service.accounts.upsert(
        sf.accounts.AccountRecord(uid="u1", name="账号一", KuroToken=VALID_KURO),
        persist=False,
    )

    async def run():
        return await service.snapshot()

    snapshot = asyncio.run(run())
    assert isinstance(snapshot["credentialStatus"], list)
    assert snapshot["credentialStatus"][0]["uid"] == "u1"
    fields = [item["field"] for item in snapshot["credentialStatus"][0]["items"]]
    assert "KuroToken" in fields
    assert snapshot["captchaAuto"] is True
    assert snapshot["autoRefreshCredentials"] is False


def test_service_login_with_password_writes_existing_account(sf, tmp_path, monkeypatch):
    service = sf.service.SignFlowService(tmp_path, codec=_FakeCodec())
    service.accounts.upsert(
        sf.accounts.AccountRecord(uid="u1", name="账号一", KuroToken=VALID_KURO),
        persist=False,
    )
    captured: dict[str, object] = {}

    async def fake_login(phone, password, *, existing_raw="", device_id="", transport=None, proxy=None):
        captured["phone"] = phone
        captured["password"] = password
        captured["existing"] = existing_raw
        return VALID_TAYGEDO

    monkeypatch.setattr(sf.token_tools, "login_taygedo_with_password", fake_login)

    async def run():
        return await service.login_taygedo_with_password("13800138000", "pw", uid="u1")

    result = asyncio.run(run())
    assert result["tokenField"] == "TaygedoToken"
    assert result["credentialId"] == ""
    assert result["account"]["uid"] == "u1"
    assert result["account"]["tokens"]["TaygedoToken"] is True
    assert service.accounts.get("u1").token("TaygedoToken") == VALID_TAYGEDO
    assert captured == {"phone": "13800138000", "password": "pw", "existing": ""}
    assert "password" not in json.dumps(result, ensure_ascii=False)


def test_service_login_with_password_stashes_pending_for_new_account(sf, tmp_path, monkeypatch):
    service = sf.service.SignFlowService(tmp_path, codec=_FakeCodec())

    async def fake_login(phone, password, *, existing_raw="", device_id="", transport=None, proxy=None):
        return VALID_TAYGEDO

    monkeypatch.setattr(sf.token_tools, "login_taygedo_with_password", fake_login)

    async def run():
        return await service.login_taygedo_with_password("13800138000", "pw", uid="")

    result = asyncio.run(run())
    assert result["account"] is None
    assert result["credentialId"]
    assert service.pending_tokens.peek(result["credentialId"]) == ("TaygedoToken", VALID_TAYGEDO)
