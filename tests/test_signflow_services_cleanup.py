"""MAA 专项森空岛接口、签到互斥/收尾判定与通知补全测试。"""

from __future__ import annotations

import asyncio
import importlib
import importlib.util
import json
import sys
import types
from datetime import datetime
from pathlib import Path

import httpx
import pytest

SRC_DIR = Path(__file__).resolve().parents[1] / "src" / "bettermas" / "signflow"


@pytest.fixture(scope="module")
def sf():
    package_name = "_bettermas_signflow_cleanup_testpkg"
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
    modules.store = importlib.import_module(f"{package_name}.store")
    modules.engine = importlib.import_module(f"{package_name}.engine")
    modules.accounts = importlib.import_module(f"{package_name}.accounts")
    modules.service = importlib.import_module(f"{package_name}.service")
    modules.skland = importlib.import_module(f"{package_name}.providers.skland")
    modules.arknights = importlib.import_module(f"{package_name}.arknights")
    modules.cleanup = importlib.import_module(f"{package_name}.cleanup")
    modules.notify = importlib.import_module(f"{package_name}.notify")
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


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


# ── 自动签到互斥 / 收尾判定 ───────────────────────────────────────────────────


def test_auto_trigger_settings_are_exclusive(sf):
    both = sf.engine.SignFlowSettings(
        enabled=True, auto_on_startup=True, auto_on_script_run=True
    ).normalized()
    assert both.auto_on_startup is True
    assert both.auto_on_script_run is False

    runtime_only = sf.engine.SignFlowSettings(
        enabled=True, auto_on_startup=False, auto_on_script_run=True
    ).normalized()
    assert runtime_only.auto_on_startup is False
    assert runtime_only.auto_on_script_run is True


def test_assess_cleanup_splits_retryable_and_problem_targets(sf):
    now = datetime(2026, 12, 23, 12, 0, tzinfo=sf.state.UTC8)
    snapshot = {
        "targets": [
            {"id": "done", "state": "done"},
            {"id": "future", "state": "pending", "dueAt": "2099-01-01T08:00:00+08:00"},
            {"id": "pending", "state": "pending", "dueAt": None},
            {
                "id": "retry",
                "state": "failed",
                "errorCode": "network",
                "waitKind": "",
            },
            {
                "id": "auth",
                "state": "waiting",
                "errorCode": "auth",
                "waitKind": "login",
            },
            {
                "id": "captcha-timeout",
                "state": "failed",
                "errorCode": "captcha",
                "waitKind": "captcha",
            },
            {"id": "blocked", "state": "blocked", "errorCode": "fatal"},
        ]
    }

    abnormal, retryable, problems = sf.cleanup.assess_cleanup(snapshot, now=now)
    assert abnormal is True
    assert retryable == ["pending", "retry"]
    assert problems == ["auth", "captcha-timeout", "blocked"]

    assert sf.cleanup.assess_cleanup(
        {"targets": [{"id": "done", "state": "done"}]}, now=now
    ) == (False, [], [])


def test_engine_trigger_cleanup_only_retries_signable_targets(sf, tmp_path):
    tz = sf.state.UTC8
    now = datetime(2026, 12, 23, 12, 0, tzinfo=tz)
    clock = Clock(now)
    period = sf.state.period_key(now, 4)
    settings = sf.engine.SignFlowSettings(enabled=True, reset_hour=4)
    targets = [
        sf.state.Target(id="a", provider="p"),
        sf.state.Target(id="b", provider="p"),
        sf.state.Target(id="c", provider="p"),
        sf.state.Target(id="d", provider="p"),
        sf.state.Target(id="e", provider="p"),
        sf.state.Target(id="f", provider="p"),
    ]
    seen: list[str] = []

    async def runner(target):
        seen.append(target.id)
        return sf.state.Outcome(
            results=[
                sf.state.GameResult(
                    key="sign", name="签到", status=sf.state.RESULT_SUCCESS, reward="ok"
                )
            ]
        )

    engine = sf.engine.SignFlowEngine(
        tmp_path,
        targets_provider=lambda: targets,
        runners={"p": runner},
        settings_provider=lambda: settings,
        clock=clock,
    )
    store = sf.store.new_store()

    def seed(target_id: str, **updates):
        record = sf.store.new_record(period, 3)
        record.update(updates)
        record["runId"] = ""
        store["targets"][target_id] = record

    seed("a", state=sf.state.STATE_PENDING)
    seed("b", state=sf.state.STATE_FAILED, attempt=3, errorCode="network")
    seed(
        "c",
        state=sf.state.STATE_WAITING,
        errorCode="auth",
        waitKind="login",
        waitUntil=None,
    )
    seed("d", state=sf.state.STATE_BLOCKED, errorCode="fatal")
    seed(
        "e",
        state=sf.state.STATE_FAILED,
        errorCode="captcha",
        waitKind="captcha",
    )
    seed("f", state=sf.state.STATE_DONE)
    sf.store.save_store(tmp_path, store)
    engine._store = store

    async def run():
        started = await engine.trigger_cleanup()
        await engine.wait_idle()
        snapshot = await engine.snapshot()
        return started, snapshot

    started, snapshot = asyncio.run(run())
    assert started == ["a", "b"]
    assert seen == ["a", "b"]
    states = {item["id"]: item["state"] for item in snapshot["targets"]}
    assert states["a"] == sf.state.STATE_DONE
    assert states["b"] == sf.state.STATE_DONE
    assert states["c"] == sf.state.STATE_WAITING
    assert states["d"] == sf.state.STATE_BLOCKED
    assert states["e"] == sf.state.STATE_FAILED


# ── 通知附送异常账号说明 ──────────────────────────────────────────────────────


def test_notification_includes_targets_without_results(sf):
    snapshot = {
        "today": "2026-12-23",
        "providerLabels": {"skland": "森空岛", "miyoushe": "米游社"},
        "targets": [
            {
                "id": "u1:skland",
                "name": "森空岛",
                "provider": "skland",
                "accountName": "账号一",
                "state": "waiting",
                "errorCode": "auth",
                "waitKind": "login",
                "error": "登录凭据已失效",
                "results": [],
            },
            {
                "id": "u2:miyoushe",
                "name": "米游社",
                "provider": "miyoushe",
                "accountName": "账号二",
                "state": "waiting",
                "errorCode": "captcha",
                "waitKind": "captcha",
                "error": "需要人机验证",
                "results": [],
            },
            {
                "id": "u3:skland",
                "name": "森空岛",
                "provider": "skland",
                "accountName": "账号三",
                "state": "done",
                "results": [],
            },
        ],
    }

    summary = sf.notify.build_signflow_notification(snapshot, ["u1:skland", "u2:miyoushe"])
    assert summary["empty"] is False
    assert summary["failed"] == 2
    statuses = {(row["account"], row["status"]) for row in summary["rows"]}
    assert statuses == {("账号一", "failed"), ("账号二", "risk")}
    assert "登录凭据已失效" in summary["text"]
    assert "需要人机验证" in summary["text"]


# ── MAA 专项：森空岛角色 / 练度服务 ───────────────────────────────────────────


def test_skland_arknights_roles_and_progression_service(sf, tmp_path, monkeypatch):
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        if request.url.path.endswith("/binding"):
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "list": [
                            {
                                "appCode": "arknights",
                                "bindingList": [
                                    {
                                        "uid": "12345",
                                        "nickName": "博士",
                                    }
                                ],
                            },
                            {
                                "appCode": "endfield",
                                "bindingList": [{"uid": "99999", "nickName": "其他"}],
                            },
                        ]
                    },
                },
            )
        if request.url.path.endswith("/player/info"):
            assert request.url.params.get("uid") == "12345"
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "chars": [
                            {
                                "charId": "char_002_amiya",
                                "evolvePhase": 2,
                                "level": 80,
                                "mainSkillLvl": 7,
                                "skills": [{"id": "sk_1", "specializeLevel": 3}],
                                "equip": [{"id": "eq_1", "level": 3, "locked": False}],
                                "unrelated": "drop",
                            }
                        ],
                        "profile": {"secret": "drop"},
                    },
                },
            )
        return httpx.Response(404)

    async def fake_device(client):
        return "B-test-device"

    async def fake_sync(client):
        return None

    monkeypatch.setattr(sf.arknights, "_device_id", fake_device)
    monkeypatch.setattr(sf.arknights, "_sync_server_time", fake_sync)
    monkeypatch.setattr(sf.skland, "_server_clock", None)

    service = sf.service.SignFlowService(tmp_path, codec=_FakeCodec())
    service.accounts.upsert(
        sf.accounts.AccountRecord(
            uid="u1",
            name="账号一",
            SklandToken=json.dumps({"cred": "cred1", "token": "tok1"}),
        ),
        persist=False,
    )
    arknights = sf.arknights.ArknightsService(
        service, transport=httpx.MockTransport(handler)
    )

    async def run():
        roles = await arknights.roles()
        first = await arknights.progression("u1", "12345")
        second = await arknights.progression("u1", "12345")
        return roles, first, second

    roles, first, second = asyncio.run(run())
    assert roles == [{"account_uid": "u1", "game_uid": "12345", "name": "博士"}]
    assert first is not None and second == first
    data, collected_at = first
    assert isinstance(collected_at, int)
    assert data == {
        "chars": [
            {
                "charId": "char_002_amiya",
                "evolvePhase": 2,
                "level": 80,
                "mainSkillLvl": 7,
                "skills": [{"id": "sk_1", "specializeLevel": 3}],
                "equip": [{"id": "eq_1", "level": 3, "locked": False}],
            }
        ]
    }
    # 第二次读取命中缓存，不再打网络
    assert seen.count("/api/v1/game/player/binding") == 1
    assert seen.count("/api/v1/game/player/info") == 1


def test_skland_arknights_service_falls_back_to_alt_ua_after_10000(sf, tmp_path, monkeypatch):
    primary, fallback = sf.skland.SIGNED_PROFILES[0], sf.skland.SIGNED_PROFILES[1]
    binding_uas: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "HEAD":
            return httpx.Response(200, headers={"Date": "Thu, 31 Dec 2026 01:00:00 GMT"})
        ua = request.headers.get("user-agent", "")
        if path == "/api/v1/auth/refresh":
            return httpx.Response(500)
        if path == "/user/oauth2/v2/grant":
            return httpx.Response(200, json={"status": 0, "data": {"code": "grant-1"}})
        if path == "/web/v1/user/auth/generate_cred_by_code":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {"token": "fresh-token", "cred": "fresh-cred", "userId": "uid-1"},
                },
            )
        if path.endswith("/binding"):
            binding_uas.append(ua)
            if ua == primary["user_agent"]:
                return httpx.Response(
                    200, json={"code": 10000, "message": "请求异常", "data": None}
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
                                "bindingList": [{"uid": "12345", "nickName": "博士"}],
                            }
                        ]
                    },
                },
            )
        return httpx.Response(404)

    async def fake_device(client):
        return "B-test-device"

    async def fake_sync(client):
        return None

    monkeypatch.setattr(sf.arknights, "_device_id", fake_device)
    monkeypatch.setattr(sf.arknights, "_sync_server_time", fake_sync)
    monkeypatch.setattr(sf.skland, "_server_clock", None)

    service = sf.service.SignFlowService(tmp_path, codec=_FakeCodec())
    service.accounts.upsert(
        sf.accounts.AccountRecord(
            uid="u1",
            name="账号一",
            SklandToken=json.dumps(
                {"oauthToken": "oauth-1", "cred": "cred1", "token": "tok1", "userId": "uid-1"}
            ),
        ),
        persist=False,
    )
    arknights = sf.arknights.ArknightsService(service, transport=httpx.MockTransport(handler))

    roles = asyncio.run(arknights.roles())
    assert roles == [{"account_uid": "u1", "game_uid": "12345", "name": "博士"}]
    # 主档 UA 持续报「请求异常」时，恢复凭据后仍失败会自动切换备用 UA 档案
    assert binding_uas[0] == primary["user_agent"]
    assert binding_uas[-1] == fallback["user_agent"]


def test_arknights_service_reissues_cred_after_refresh_then_10002(sf, tmp_path, monkeypatch):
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
        if path.endswith("/binding"):
            binding_calls += 1
            if binding_calls == 1:
                return httpx.Response(
                    200, json={"code": 10000, "message": "请求异常", "data": None}
                )
            if binding_calls == 2:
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
                                "bindingList": [{"uid": "12345", "nickName": "博士"}],
                            }
                        ]
                    },
                },
            )
        return httpx.Response(404)

    async def fake_device(client):
        return "B-test-device"

    async def fake_sync(client):
        return None

    monkeypatch.setattr(sf.arknights, "_device_id", fake_device)
    monkeypatch.setattr(sf.arknights, "_sync_server_time", fake_sync)
    monkeypatch.setattr(sf.skland, "_server_clock", None)

    service = sf.service.SignFlowService(tmp_path, codec=_FakeCodec())
    service.accounts.upsert(
        sf.accounts.AccountRecord(
            uid="u1",
            name="账号一",
            SklandToken=json.dumps(
                {"oauthToken": "oauth-1", "cred": "cred1", "token": "tok1", "userId": "uid-1"}
            ),
        ),
        persist=False,
    )
    arknights = sf.arknights.ArknightsService(service, transport=httpx.MockTransport(handler))

    roles = asyncio.run(arknights.roles())
    assert roles == [{"account_uid": "u1", "game_uid": "12345", "name": "博士"}]
    assert events == ["refresh", "grant", "cred_by_code"]
    assert binding_calls == 3
    updated = service.accounts.get("u1").SklandToken
    assert json.loads(updated)["cred"] == "fresh-cred"


def test_arknights_service_cred_only_refresh_rate_limit_is_not_auth_failure(
    sf, tmp_path, monkeypatch
):
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        paths.append(path)
        if request.method == "HEAD":
            return httpx.Response(200, headers={"Date": "Thu, 31 Dec 2026 01:00:00 GMT"})
        if path.endswith("/binding"):
            return httpx.Response(
                200, json={"code": 10000, "message": "请求异常", "data": None}
            )
        if path == "/api/v1/auth/refresh":
            return httpx.Response(429, headers={"Retry-After": "60"})
        if path == "/user/oauth2/v2/grant":
            raise AssertionError("cred-only 凭据不应尝试 OAuth 重签")
        return httpx.Response(404)

    async def fake_device(client):
        return "B-test-device"

    async def fake_sync(client):
        return None

    monkeypatch.setattr(sf.arknights, "_device_id", fake_device)
    monkeypatch.setattr(sf.arknights, "_sync_server_time", fake_sync)
    monkeypatch.setattr(sf.skland, "_server_clock", None)

    service = sf.service.SignFlowService(tmp_path, codec=_FakeCodec())
    raw = json.dumps({"cred": "cred1", "token": "tok1", "userId": "uid-1"})
    service.accounts.upsert(
        sf.accounts.AccountRecord(uid="u1", name="账号一", SklandToken=raw),
        persist=False,
    )
    arknights = sf.arknights.ArknightsService(
        service, transport=httpx.MockTransport(handler), sleep=lambda _seconds: None
    )
    cache = arknights._account_cache("u1", raw)
    with pytest.raises(sf.skland._RateLimitError) as excinfo:
        asyncio.run(arknights._fetch("u1", raw, cache))
    assert not isinstance(excinfo.value, sf.skland._AuthExpired)
    assert "429" in str(excinfo.value)
    assert paths.count("/api/v1/auth/refresh") == 1
    assert "/user/oauth2/v2/grant" not in paths


def test_arknights_service_signed_get_rate_limit_retries(sf):
    calls: list[httpx.Request] = []
    waits: list[float] = []

    async def sleep(seconds):
        waits.append(float(seconds))

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "HEAD":
            return httpx.Response(200, headers={"Date": "Thu, 31 Dec 2026 01:00:00 GMT"})
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "1"})
        return httpx.Response(200, json={"code": 0, "data": {"list": []}})

    service = sf.arknights.ArknightsService(None, sleep=sleep)
    credential = {"oauthToken": "", "token": "tok1", "cred": "cred1", "userId": "uid-1"}

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await service._signed_get(
                client, sf.skland.BINDING_URL, credential, "Bdev"
            )

    payload = asyncio.run(run())
    assert payload["code"] == 0
    assert len(calls) == 2
    assert waits == [1.0]
    primary_ua = sf.skland.SIGNED_PROFILES[0]["user_agent"]
    assert all(req.headers["user-agent"] == primary_ua for req in calls)


def test_update_token_if_unchanged_does_not_overwrite_new_credential(sf, tmp_path):
    store = sf.accounts.AccountsStore(tmp_path, _FakeCodec())
    store.upsert(
        sf.accounts.AccountRecord(
            uid="u1", name="账号", SklandToken="old-token"
        ),
        persist=False,
    )
    assert store.update_token_if_unchanged("u1", "SklandToken", "old-token", "new-token") == "saved"
    assert store.update_token_if_unchanged("u1", "SklandToken", "old-token", "stale") == "conflict"
    assert store.get("u1").SklandToken == "new-token"
    assert store.update_token_if_unchanged("missing", "SklandToken", "x", "y") == "missing"