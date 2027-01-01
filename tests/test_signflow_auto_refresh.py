"""SignFlow 签到前自动刷新凭据与刷新退避测试。"""

from __future__ import annotations

import asyncio
import importlib
import importlib.util
import json
import sys
import types
from datetime import datetime, timedelta
from pathlib import Path

import pytest

SRC_DIR = Path(__file__).resolve().parents[1] / "src" / "bettermas" / "signflow"


@pytest.fixture(scope="module")
def sf():
    package_name = "_bettermas_signflow_autorefresh_testpkg"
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
    modules.service = importlib.import_module(f"{package_name}.service")
    modules.token_tools = importlib.import_module(f"{package_name}.token_tools")
    modules.refresh_state = importlib.import_module(f"{package_name}.refresh_state")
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

    def advance(self, **kwargs) -> None:
        self.now = self.now + timedelta(**kwargs)


VALID_SKLAND = json.dumps(
    {
        "oauthToken": "oauth-" + "a" * 40,
        "token": "tok-" + "b" * 40,
        "cred": "cred-" + "c" * 40,
    }
)
VALID_KURO = json.dumps(
    {"token": "kurotoken123456", "devCode": "dev1", "distinctId": "dis1"}
)


def _skland_token(serial: int) -> str:
    return json.dumps(
        {
            "oauthToken": f"oauth-new-{serial}-" + "a" * 30,
            "token": f"tok-new-{serial}-" + "b" * 30,
            "cred": f"cred-new-{serial}-" + "c" * 30,
        }
    )


def _settings(sf, *, auto: bool):
    return lambda: sf.engine.SignFlowSettings(
        enabled=True, auto_refresh_credentials=auto
    )


def _make_target(sf, uid: str = "u1", *, target_id: str = "u1:skland"):
    return sf.state.Target(
        id=target_id,
        name="账号一",
        provider="skland",
        account_uid=uid,
        account_name="账号一",
    )


def _make_provider(sf, *, name: str = "skland", token_field: str = "SklandToken"):
    class FakeProvider:
        def __init__(self) -> None:
            self.name = name
            self.label = name
            self.sign_calls: list[dict[str, str]] = []

        def build_targets(self, account):
            return []

        async def sign(self, ctx):
            self.sign_calls.append(
                {"uid": ctx.account.uid, "token": ctx.account.token(token_field)}
            )
            return sf.state.Outcome(
                results=[sf.state.GameResult(key="checkin", status=sf.state.RESULT_SUCCESS)]
            )

    return FakeProvider()


def test_auto_refresh_runs_before_sign_and_respects_cooldown(
    sf, tmp_path, monkeypatch
):
    clock = Clock(datetime(2027, 1, 1, 8, 0, tzinfo=sf.state.UTC8))
    service = sf.service.SignFlowService(
        tmp_path,
        codec=_FakeCodec(),
        settings_provider=_settings(sf, auto=True),
        clock=clock,
    )
    service.accounts.upsert(
        sf.accounts.AccountRecord(uid="u1", name="账号一", SklandToken=VALID_SKLAND),
        persist=False,
    )
    calls: list[str] = []

    async def fake_refresh(field, raw, *, transport=None, proxy=None):
        calls.append(field)
        return _skland_token(len(calls))

    monkeypatch.setattr(sf.token_tools, "refresh_field", fake_refresh)
    provider = _make_provider(sf)
    runner = service._runner_for(provider)
    target = _make_target(sf)

    async def scenario():
        outcome = await runner(target)
        assert outcome.results[0].status == sf.state.RESULT_SUCCESS
        assert calls == ["SklandToken"]
        assert len(provider.sign_calls) == 1
        assert "tok-new-1-" in provider.sign_calls[0]["token"]

        clock.advance(hours=1)
        await runner(target)
        assert calls == ["SklandToken"]
        assert len(provider.sign_calls) == 2
        assert "tok-new-1-" in provider.sign_calls[1]["token"]

        clock.advance(hours=11, seconds=1)
        await runner(target)
        assert calls == ["SklandToken", "SklandToken"]
        assert "tok-new-2-" in provider.sign_calls[2]["token"]

    asyncio.run(scenario())
    state_file = tmp_path / sf.refresh_state.REFRESH_STATE_FILE
    assert state_file.exists()


def test_auto_refresh_disabled_and_unsupported_provider_skip(
    sf, tmp_path, monkeypatch
):
    clock = Clock(datetime(2027, 1, 1, 8, 0, tzinfo=sf.state.UTC8))
    calls: list[str] = []

    async def fake_refresh(field, raw, *, transport=None, proxy=None):
        calls.append(field)
        return _skland_token(len(calls))

    monkeypatch.setattr(sf.token_tools, "refresh_field", fake_refresh)

    disabled = sf.service.SignFlowService(
        tmp_path / "disabled",
        codec=_FakeCodec(),
        settings_provider=_settings(sf, auto=False),
        clock=clock,
    )
    disabled.accounts.upsert(
        sf.accounts.AccountRecord(uid="u1", name="账号一", SklandToken=VALID_SKLAND),
        persist=False,
    )
    provider = _make_provider(sf)
    runner = disabled._runner_for(provider)
    target = _make_target(sf)

    unsupported = sf.service.SignFlowService(
        tmp_path / "unsupported",
        codec=_FakeCodec(),
        settings_provider=_settings(sf, auto=True),
        clock=clock,
    )
    unsupported.accounts.upsert(
        sf.accounts.AccountRecord(uid="u2", name="账号二", KuroToken=VALID_KURO),
        persist=False,
    )
    kuro_provider = _make_provider(sf, name="kuro", token_field="KuroToken")
    kuro_runner = unsupported._runner_for(kuro_provider)
    kuro_target = sf.state.Target(
        id="u2:kuro",
        name="账号二",
        provider="kuro",
        account_uid="u2",
        account_name="账号二",
    )

    async def scenario():
        await runner(target)
        await kuro_runner(kuro_target)

    asyncio.run(scenario())
    assert calls == []
    assert provider.sign_calls[0]["token"] == VALID_SKLAND
    assert kuro_provider.sign_calls[0]["token"] == VALID_KURO


def test_auto_refresh_skips_invalid_credential(sf, tmp_path, monkeypatch):
    clock = Clock(datetime(2027, 1, 1, 8, 0, tzinfo=sf.state.UTC8))
    invalid_skland = json.dumps(
        {"oauthToken": "only-oauth", "cred": "cred-only"}
    )
    service = sf.service.SignFlowService(
        tmp_path,
        codec=_FakeCodec(),
        settings_provider=_settings(sf, auto=True),
        clock=clock,
    )
    service.accounts.upsert(
        sf.accounts.AccountRecord(
            uid="u1", name="账号一", SklandToken=invalid_skland
        ),
        persist=False,
    )
    calls: list[str] = []

    async def fake_refresh(field, raw, *, transport=None, proxy=None):
        calls.append(field)
        return _skland_token(len(calls))

    monkeypatch.setattr(sf.token_tools, "refresh_field", fake_refresh)
    provider = _make_provider(sf)
    runner = service._runner_for(provider)
    target = sf.state.Target(
        id="u1:skland",
        name="账号一",
        provider="skland",
        account_uid="u1",
        account_name="账号一",
    )

    asyncio.run(runner(target))
    assert calls == []
    assert provider.sign_calls[0]["token"] == invalid_skland
    status = sf.token_tools.account_credential_status(service.accounts.get("u1"))
    items = {item["field"]: item for item in status["items"]}
    assert items["SklandToken"]["valid"] is False
    assert items["SklandToken"]["refreshable"] is False


def test_auto_refresh_failure_backoff_still_runs_checkin(
    sf, tmp_path, monkeypatch
):
    clock = Clock(datetime(2027, 1, 1, 8, 0, tzinfo=sf.state.UTC8))
    service = sf.service.SignFlowService(
        tmp_path,
        codec=_FakeCodec(),
        settings_provider=_settings(sf, auto=True),
        clock=clock,
    )
    service.accounts.upsert(
        sf.accounts.AccountRecord(uid="u1", name="账号一", SklandToken=VALID_SKLAND),
        persist=False,
    )
    calls: list[str] = []

    async def failing_refresh(field, raw, *, transport=None, proxy=None):
        calls.append(field)
        raise ValueError("刷新凭据已过期，请重新登录")

    monkeypatch.setattr(sf.token_tools, "refresh_field", failing_refresh)
    provider = _make_provider(sf)
    runner = service._runner_for(provider)
    target = _make_target(sf)

    async def scenario():
        await runner(target)
        assert len(calls) == 1
        assert provider.sign_calls[0]["token"] == VALID_SKLAND

        # 1 小时退避期内再次签到不会再请求刷新
        clock.advance(minutes=30)
        await runner(target)
        assert len(calls) == 1
        assert len(provider.sign_calls) == 2

        # 超过首次退避后重试一次，失败计数递增，下次退避变为 2 小时
        clock.advance(minutes=31)
        await runner(target)
        assert len(calls) == 2
        assert len(provider.sign_calls) == 3
        entry = service._refresh_state.entry("u1", "SklandToken")
        assert entry["failureCount"] == 2

        clock.advance(hours=1)
        await runner(target)
        assert len(calls) == 2
        clock.advance(hours=1, seconds=1)
        await runner(target)
        assert len(calls) == 3

    asyncio.run(scenario())


def test_auto_refresh_serializes_concurrent_targets(sf, tmp_path, monkeypatch):
    clock = Clock(datetime(2027, 1, 1, 8, 0, tzinfo=sf.state.UTC8))
    service = sf.service.SignFlowService(
        tmp_path,
        codec=_FakeCodec(),
        settings_provider=_settings(sf, auto=True),
        clock=clock,
    )
    service.accounts.upsert(
        sf.accounts.AccountRecord(uid="u1", name="账号一", SklandToken=VALID_SKLAND),
        persist=False,
    )
    calls: list[str] = []
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_refresh(field, raw, *, transport=None, proxy=None):
        calls.append(field)
        started.set()
        await release.wait()
        return _skland_token(len(calls))

    monkeypatch.setattr(sf.token_tools, "refresh_field", slow_refresh)
    provider = _make_provider(sf)
    runner = service._runner_for(provider)
    target_one = _make_target(sf, target_id="u1:skland:a")
    target_two = _make_target(sf, target_id="u1:skland:b")

    async def scenario():
        first = asyncio.create_task(runner(target_one))
        await asyncio.wait_for(started.wait(), timeout=1)
        second = asyncio.create_task(runner(target_two))
        await asyncio.sleep(0.05)
        assert calls == ["SklandToken"]
        release.set()
        await asyncio.gather(first, second)

    asyncio.run(scenario())
    assert calls == ["SklandToken"]
    assert len(provider.sign_calls) == 2
    assert all("tok-new-1-" in item["token"] for item in provider.sign_calls)


def test_manual_refresh_and_login_skip_auto_refresh_cooldown(
    sf, tmp_path, monkeypatch
):
    clock = Clock(datetime(2027, 1, 1, 8, 0, tzinfo=sf.state.UTC8))
    service = sf.service.SignFlowService(
        tmp_path,
        codec=_FakeCodec(),
        settings_provider=_settings(sf, auto=True),
        clock=clock,
    )
    service.accounts.upsert(
        sf.accounts.AccountRecord(uid="u1", name="账号一", SklandToken=VALID_SKLAND),
        persist=False,
    )
    calls: list[str] = []

    async def fake_refresh(field, raw, *, transport=None, proxy=None):
        calls.append(field)
        return _skland_token(len(calls))

    monkeypatch.setattr(sf.token_tools, "refresh_field", fake_refresh)
    provider = _make_provider(sf)
    runner = service._runner_for(provider)
    target = _make_target(sf)

    async def scenario():
        # 手动刷新成功后，12 小时内签到前自动刷新应跳过
        result = await service.refresh_credentials("u1", ["SklandToken"])
        assert result["items"][0]["refreshed"] is True
        assert calls == ["SklandToken"]
        await runner(target)
        assert calls == ["SklandToken"]
        assert "tok-new-1-" in provider.sign_calls[0]["token"]

        # 重新登录写入的新凭据同样会进入刷新冷却
        clock.advance(minutes=10)
        service.write_login_token("u1", "SklandToken", _skland_token(99))
        await runner(target)
        assert calls == ["SklandToken"]

        # 超过 12 小时后恢复自动刷新
        clock.advance(hours=12, seconds=1)
        await runner(target)
        assert calls == ["SklandToken", "SklandToken"]

    asyncio.run(scenario())


def test_refresh_state_store_persists_cooldown_backoff_and_corruption(sf, tmp_path):
    state_mod = sf.refresh_state
    store = state_mod.CredentialRefreshStateStore(tmp_path)
    tz = sf.state.UTC8
    now = datetime(2027, 1, 1, 8, 0, tzinfo=tz)

    assert store.should_attempt("u1", "SklandToken", now) is True
    store.record_failure("u1", "SklandToken", now, "已过期")
    assert store.should_attempt("u1", "SklandToken", now + timedelta(minutes=59)) is False
    assert store.should_attempt("u1", "SklandToken", now + timedelta(hours=1)) is True
    store.record_failure(
        "u1", "SklandToken", now + timedelta(hours=1), "仍失败"
    )
    entry = store.entry("u1", "SklandToken")
    assert entry["failureCount"] == 2
    assert store.should_attempt(
        "u1", "SklandToken", now + timedelta(hours=2, minutes=59)
    ) is False
    assert store.should_attempt("u1", "SklandToken", now + timedelta(hours=3)) is True

    reloaded = state_mod.CredentialRefreshStateStore(tmp_path)
    assert reloaded.entry("u1", "SklandToken")["failureCount"] == 2

    reloaded.record_success("u1", "SklandToken", now + timedelta(hours=3), "已更新")
    entry = reloaded.entry("u1", "SklandToken")
    assert entry["failureCount"] == 0
    assert entry["lastMessage"] == "已更新"
    assert reloaded.should_attempt(
        "u1", "SklandToken", now + timedelta(hours=14, minutes=59)
    ) is False
    assert reloaded.should_attempt(
        "u1", "SklandToken", now + timedelta(hours=15)
    ) is True

    reloaded.remove_account("u1")
    assert reloaded.entry("u1", "SklandToken") == {}

    corrupt_dir = tmp_path / "corrupt"
    corrupt_dir.mkdir()
    (corrupt_dir / state_mod.REFRESH_STATE_FILE).write_text(
        "{not valid json", encoding="utf-8"
    )
    recovered = state_mod.CredentialRefreshStateStore(corrupt_dir)
    assert recovered.should_attempt("u1", "SklandToken", now) is True
    recovered.record_success("u1", "SklandToken", now, "ok")
    assert state_mod.CredentialRefreshStateStore(corrupt_dir).entry(
        "u1", "SklandToken"
    )["lastMessage"] == "ok"
