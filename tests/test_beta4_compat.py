"""AUTO-MAS 5.10（beta.4 / beta.5）/ 官方 SignFlow 共存与新版设置页动效回归测试。"""

from __future__ import annotations

import asyncio
import importlib
import importlib.util
import json
import logging
import shutil
import subprocess
import sys
import tomllib
import types
from pathlib import Path

import pytest
from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parents[1]
COMPAT_PATH = ROOT / "src" / "bettermas" / "service_compat.py"
DECLARED = {
    "signflow.skland.roles": "skland_roles",
    "signflow.skland.progression": "skland_progression",
}
RECORDER = {"obs.save_replay": "save_replay"}


@pytest.fixture(scope="module")
def compat():
    name = "_bettermas_service_compat_test"
    spec = importlib.util.spec_from_file_location(name, COMPAT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    try:
        yield module
    finally:
        sys.modules.pop(name, None)


class _FakeServiceRegistry:
    """复刻宿主 ServiceRegistry 的跨 owner 重名拒绝语义。"""

    def __init__(self) -> None:
        self._services: dict[str, object] = {}
        self._owners: dict[str, str] = {}

    def register(self, name: str, value: object, *, owner: str) -> None:
        if name in self._services and self._owners.get(name) != owner:
            raise RuntimeError(f"服务 {name} 已被插件 {self._owners[name]} 注册")
        self._services[name] = value
        self._owners[name] = owner

    def unregister(self, name: str, *, owner: str | None = None) -> None:
        if name not in self._services:
            return
        if owner is not None and self._owners.get(name) != owner:
            return
        self._services.pop(name, None)
        self._owners.pop(name, None)

    def unregister_owner(self, owner: str) -> None:
        for name in [n for n, o in self._owners.items() if o == owner]:
            self._services.pop(name, None)
            self._owners.pop(name, None)

    def list_services(self) -> dict[str, str]:
        return dict(self._owners)

    def get(self, name: str, default: object = None) -> object:
        return self._services.get(name, default)


def _record(
    plugin_name: str,
    *,
    enabled: bool = True,
    provides: dict[str, str] | None = None,
    state: str | None = None,
) -> types.SimpleNamespace:
    info = types.SimpleNamespace(
        plugin_name=plugin_name,
        enabled=enabled,
        source="installed",
    )
    if state is not None:
        info.state = state
    plugin_cls = None
    if provides is not None:
        plugin_cls = type(
            f"_{plugin_name}_plugin",
            (),
            {"provides_services": dict(provides)},
        )
    return types.SimpleNamespace(info=info, _plugin_cls=plugin_cls)


def _register_all(
    services: _FakeServiceRegistry, mapping: dict[str, str], *, owner: str
) -> None:
    for service_name in mapping:
        services.register(service_name, object(), owner=owner)


def test_legacy_light_recorder_record_does_not_block_obs_service(compat):
    """旧独立录屏停用后仍留在注册表，但不应挡住 BetterMas 接管回放服务。"""
    records = [
        _record("bettermas"),
        _record("light_recorder", enabled=False, provides=RECORDER),
    ]
    services = _FakeServiceRegistry()
    assert (
        compat.resolve_provided_services(RECORDER, services, records)
        == RECORDER
    )
    # 旧插件仍在运行并占用服务时，BetterMas 仍然让出，避免注册冲突。
    services.register("obs.save_replay", object(), owner="light_recorder")
    assert compat.resolve_provided_services(RECORDER, services, records) == {}


def test_legacy_light_recorder_enabled_yields_obs_service(compat):
    """旧版 light_recorder 仍启用时，BetterMas 必须让出 obs.save_replay。"""
    records = [
        _record("bettermas"),
        _record("light_recorder", enabled=True, provides=RECORDER),
    ]
    services = _FakeServiceRegistry()
    assert compat.resolve_provided_services(RECORDER, services, records) == {}
    # 旧插件停用后（仅剩注册表记录），BetterMas 才能安全接管并注册。
    compat_enabled = [
        _record("bettermas"),
        _record("light_recorder", enabled=False, provides=RECORDER),
    ]
    provided = compat.resolve_provided_services(RECORDER, services, compat_enabled)
    assert provided == RECORDER
    _register_all(services, provided, owner="bettermas")
    assert services._owners == {"obs.save_replay": "bettermas"}


def test_initial_services_yield_obs_when_official_obs_replay_present(compat):
    """官方 OBS 启用/切换时让出；停用时允许接管；worker 仍按安装状态让出。"""
    assert (
        compat.initial_provided_services(
            RECORDER, [], obs_replay_installed=False
        )
        == RECORDER
    )
    assert (
        compat.initial_provided_services(RECORDER, [], obs_replay_installed=True)
        == {}
    )
    records = [
        _record("bettermas"),
        _record("obs_replay", enabled=False, state="disabled", provides=RECORDER),
    ]
    # 官方 OBS 插件停用时，BetterMas 可以声明并接管 obs.save_replay。
    assert (
        compat.initial_provided_services(
            RECORDER, records, obs_replay_installed=False
        )
        == RECORDER
    )
    mixed = {**DECLARED, **RECORDER}
    assert compat.initial_provided_services(
        mixed,
        records,
        official_installed=False,
        obs_replay_installed=False,
    ) == mixed
    # 官方 OBS 启用后必须让出。
    records[1] = _record(
        "obs_replay", enabled=True, state="enabled", provides=RECORDER
    )
    assert (
        compat.initial_provided_services(
            mixed,
            records,
            official_installed=False,
            obs_replay_installed=False,
        )
        == DECLARED
    )


def test_resolve_yields_obs_service_to_official_obs_replay(compat):
    """官方 obs_replay 停用时 BetterMas 接管，启用后让出。"""
    services = _FakeServiceRegistry()
    records = [
        _record("bettermas", enabled=True),
        _record("obs_replay", enabled=False, state="disabled", provides=RECORDER),
    ]
    assert (
        compat.resolve_provided_services(RECORDER, services, records) == RECORDER
    )
    # BetterMas 自己注册后再次判定仍应保留该服务，不应把自己的服务当占用。
    _register_all(services, RECORDER, owner="bettermas")
    assert (
        compat.resolve_provided_services(RECORDER, services, records) == RECORDER
    )
    services.unregister_owner("bettermas")

    # 官方 OBS 启用后 BetterMas 让出，由官方注册同名服务。
    records[1] = _record(
        "obs_replay", enabled=True, state="enabled", provides=RECORDER
    )
    assert compat.resolve_provided_services(RECORDER, services, records) == {}
    _register_all(services, RECORDER, owner="obs_replay")
    assert services._owners == {"obs.save_replay": "obs_replay"}


def test_obs_replay_active_state_transitions(compat):
    """官方 OBS 启停切换过程中保持让出，真正落 disabled 后才允许接管。"""
    record = _record("obs_replay", enabled=False, state="disabled")
    records = [_record("bettermas"), record]
    for state in ("enabling", "enabled", "reloading", "disabling"):
        record.info.state = state
        assert compat.official_obs_replay_active(records) is True
    for state in ("disabled", "unloaded", "fault_runtime"):
        record.info.state = state
        assert compat.official_obs_replay_active(records) is False
    assert compat.official_obs_replay_active([], state_override="enabling") is True
    assert compat.official_obs_replay_active([], state_override="disabled") is False


def test_signflow_enabled_first_then_bettermas(compat):
    """官方 SignFlow 先启用并注册服务，BetterMas 后启用不冲突。"""
    services = _FakeServiceRegistry()
    records = [
        _record("signflow", enabled=True, provides=DECLARED),
        _record("bettermas", enabled=True),
    ]
    _register_all(services, DECLARED, owner="signflow")

    provided = compat.resolve_provided_services(
        DECLARED, services, records, plugin_name="bettermas"
    )
    assert provided == {}
    _register_all(services, provided, owner="bettermas")
    assert services.get("signflow.skland.roles") is not None


def test_bettermas_enabled_first_then_signflow(compat):
    """BetterMas 先启用时也让出，后启用的官方 SignFlow 不会注册失败。"""
    services = _FakeServiceRegistry()
    records = [
        _record("bettermas", enabled=True),
        _record("signflow", enabled=True, provides=DECLARED),
    ]

    provided = compat.resolve_provided_services(
        DECLARED, services, records, plugin_name="bettermas"
    )
    assert provided == {}
    _register_all(services, provided, owner="bettermas")

    # 官方 SignFlow 随后启用并注册同名服务，不应撞上 BetterMas。
    _register_all(services, DECLARED, owner="signflow")
    assert services.get("signflow.skland.roles") is not None
    assert services.get("signflow.skland.progression") is not None


def test_official_signflow_disabled_and_reloaded(compat):
    """官方 SignFlow 停用/重载后不会导致 BetterMas 抢占或注册冲突。"""
    services = _FakeServiceRegistry()
    records = [
        _record("signflow", enabled=False, provides=DECLARED),
        _record("bettermas", enabled=True),
    ]

    # 官方停用期间服务为空，但注册表记录仍在：BetterMas 仍保持让位。
    assert compat.resolve_provided_services(
        DECLARED, services, records, plugin_name="bettermas"
    ) == {}
    assert services.get("signflow.skland.roles") is None

    # 重新启用 / 重载官方 SignFlow：先注册、再注销、再注册，均成功且 owner 不变。
    _register_all(services, DECLARED, owner="signflow")
    services.unregister_owner("signflow")
    assert compat.resolve_provided_services(
        DECLARED, services, records, plugin_name="bettermas"
    ) == {}
    _register_all(services, DECLARED, owner="signflow")
    assert set(services._owners.values()) == {"signflow"}


def test_legacy_without_official_signflow_still_provides(compat):
    """未安装官方 SignFlow 的旧宿主继续由 BetterMas 兼容提供。"""
    services = _FakeServiceRegistry()
    records = [_record("bettermas", enabled=True)]
    provided = compat.resolve_provided_services(
        DECLARED, services, records, plugin_name="bettermas"
    )
    assert provided == DECLARED
    _register_all(services, provided, owner="bettermas")


def test_missing_resolver_is_not_treated_as_query_error(compat, caplog):
    """旧版宿主没有 resolver 时仍可按注册表提供，不产生告警。"""
    with caplog.at_level(logging.DEBUG, logger="bettermas"):
        provided = compat.resolve_provided_services(
            DECLARED, None, [_record("bettermas")]
        )
    assert provided == DECLARED
    assert "告警" not in caplog.text
    assert "跳过提供该服务" not in caplog.text


def test_resolver_query_error_skips_service_with_warning(compat, caplog):
    """resolver 查询异常时按已占用处理并记录 warning，不继续注册。"""

    class BrokenResolver:
        def get(self, name: str, default: object = None) -> object:
            raise RuntimeError("resolver down")

    with caplog.at_level(logging.WARNING, logger="bettermas"):
        provided = compat.resolve_provided_services(
            DECLARED, BrokenResolver(), [_record("bettermas")]
        )
    assert provided == {}
    assert "resolver down" in caplog.text
    assert "跳过提供该服务" in caplog.text


def test_other_plugin_declared_service_is_yielded(compat):
    services = _FakeServiceRegistry()
    records = [
        _record("bettermas"),
        _record("other_provider", provides={"signflow.skland.roles": "roles"}),
    ]
    provided = compat.resolve_provided_services(DECLARED, services, records)
    assert provided == {"signflow.skland.progression": "skland_progression"}


def test_plugin_name_fallback_when_worker_has_no_record(compat):
    """worker 构造插件时不传 record，读取 plugin_name 会抛错，必须安全回退。"""

    class _WorkerPlugin:
        @property
        def plugin_name(self):
            raise RuntimeError("插件注册表项已回收")

    assert compat.plugin_name_or_default(_WorkerPlugin()) == "bettermas"
    assert (
        compat.plugin_name_or_default(
            types.SimpleNamespace(plugin_name="custom_name")
        )
        == "custom_name"
    )
    assert compat.plugin_name_or_default(object()) == "bettermas"


def test_initial_services_yield_when_official_registry_or_package_exists(compat):
    """官方存在时类级也不声明 signflow.*，旧环境才保留兼容声明。"""
    assert (
        compat.initial_provided_services(DECLARED, [], official_installed=False)
        == DECLARED
    )
    official = [_record("signflow", provides=DECLARED)]
    assert (
        compat.initial_provided_services(
            DECLARED, official, official_installed=False
        )
        == {}
    )
    assert (
        compat.initial_provided_services(DECLARED, [], official_installed=True)
        == {}
    )
    mixed = {**DECLARED, "bettermas.extra": "method"}
    assert compat.initial_provided_services(
        mixed, [], official_installed=True
    ) == {"bettermas.extra": "method"}


def _select_worker_provider(enabled, service_name):
    """复刻宿主 collect_service_plugins 的 provider_by_service 覆盖规则。"""

    provider_by_service = {}
    for record in enabled:
        provides = getattr(record._plugin_cls, "provides_services", None) or {}
        for name in provides:
            provider_by_service[name] = record
    return provider_by_service.get(service_name)


def test_worker_provider_collection_selects_official_signflow(compat):
    """两者都启用时，宿主收集 worker provider 应选中官方 SignFlow。"""
    official_cls = type(
        "_official_signflow_plugin", (), {"provides_services": dict(DECLARED)}
    )
    bettermas_cls = type(
        "_bettermas_plugin",
        (),
        {
            "provides_services": compat.initial_provided_services(
                DECLARED, [], official_installed=True
            )
        },
    )
    official = types.SimpleNamespace(
        info=types.SimpleNamespace(plugin_name="signflow"),
        _plugin_cls=official_cls,
    )
    bettermas = types.SimpleNamespace(
        info=types.SimpleNamespace(plugin_name="bettermas"),
        _plugin_cls=bettermas_cls,
    )
    for enabled in ([official, bettermas], [bettermas, official]):
        for service_name in DECLARED:
            provider = _select_worker_provider(enabled, service_name)
            assert provider is official
            assert provider.info.plugin_name == "signflow"


def test_worker_bettermas_before_signflow_does_not_conflict(compat):
    """worker 无 plugin_registry 时，官方存在也让出；BetterMas 先装配不冲突。"""
    services = _FakeServiceRegistry()
    # beta.4 子执行器没有主进程 plugin_registry，但环境中存在官方 signflow 包。
    bettermas_provides = compat.initial_provided_services(
        DECLARED, (), official_installed=True
    )
    assert bettermas_provides == {}

    # worker 按 service_specs 顺序装配：BetterMas 在官方 SignFlow 之前。
    for owner, provides in (
        ("bettermas", bettermas_provides),
        ("signflow", DECLARED),
    ):
        for service_name in provides:
            services.register(service_name, object(), owner=owner)

    assert services._owners == {
        "signflow.skland.roles": "signflow",
        "signflow.skland.progression": "signflow",
    }


@pytest.fixture
def plugin_module(monkeypatch):
    """用最小的 auto_mas_core 替身加载真实 BetterMasPlugin（需要 pydantic/fastapi）。"""

    if sys.platform != "win32":
        pytest.skip("BetterMasPlugin 顶层绑定 Win32 DLL，仅 Windows 可加载")
    pytest.importorskip("pydantic")
    pytest.importorskip("fastapi")
    from enum import Enum

    from pydantic import BaseModel, ConfigDict

    fake = types.ModuleType("auto_mas_core")
    fake.PLUGIN_API_VERSION = "6"

    class _Model(BaseModel):
        model_config = ConfigDict(extra="allow", arbitrary_types_allowed=True)

    class ConfigGroup(_Model):
        pass

    class PluginConfig(_Model):
        pass

    class UiVisibility(Enum):
        DISABLE = "disable"

    def ui(**kwargs):
        return kwargs

    def plugin_route(*args, **kwargs):
        def decorator(func):
            return func

        return decorator

    class BasePlugin:
        def __init__(self, config=None, record=None):
            self.config = config
            self._record_ref = record
            self.services = None

        @property
        def plugin_name(self):
            if self._record_ref is None:
                raise RuntimeError("插件注册表项已回收")
            return self._record_ref.info.plugin_name

        def bind_services(self, services):
            self.services = services

        def bind_background_tasks(self, background_tasks):
            self.background_tasks = background_tasks

        async def pre_enable(self):
            return None

        async def on_enable(self):
            return None

    class ToolEntry(_Model):
        pass

    class ToolDecl:
        def __init__(self, tool_class):
            self.tool_class = tool_class

    class ToolPlugin(BasePlugin):
        tool_type_key = ""

        def __init__(self, config=None, record=None):
            super().__init__(config=config, record=record)
            key = self.tool_type_key
            if not isinstance(key, str) or not key or key != key.strip():
                raise ValueError("工具插件须声明非空 tool_type_key")
            decl = getattr(self, "decl", None)
            if not isinstance(decl, ToolDecl) or not isinstance(
                getattr(decl, "tool_class", None), type
            ):
                raise ValueError("工具插件须以 ToolDecl 声明 ToolEntry 配置类型")

    class ScriptAdapterPlugin(BasePlugin):
        pass

    class GameAdapterPlugin(BasePlugin):
        pass

    fake.Config = types.SimpleNamespace()
    fake.BasePlugin = BasePlugin
    fake.ConfigGroup = ConfigGroup
    fake.PluginConfig = PluginConfig
    fake.ToolEntry = ToolEntry
    fake.ToolDecl = ToolDecl
    fake.ToolPlugin = ToolPlugin
    fake.ScriptAdapterPlugin = ScriptAdapterPlugin
    fake.GameAdapterPlugin = GameAdapterPlugin
    fake.UiVisibility = UiVisibility
    fake.plugin_route = plugin_route
    fake.ui = ui
    fake.__path__ = []

    host_mod = types.ModuleType("auto_mas_core.host")
    host_mod.__path__ = []
    utils_mod = types.ModuleType("auto_mas_core.host.utils")

    class ProcessRunner:
        pass

    utils_mod.ProcessRunner = ProcessRunner
    utils_mod.get_logger = lambda name: logging.getLogger(name)
    utils_mod.is_remote_request = lambda: False
    utils_mod.process_platform = lambda: "windows"
    host_mod.utils = utils_mod
    exec_mod = types.ModuleType("auto_mas_core.execution_session")
    exec_mod.is_worker = lambda: False
    fake.host = host_mod
    fake.execution_session = exec_mod

    monkeypatch.setitem(sys.modules, "auto_mas_core.host", host_mod)
    monkeypatch.setitem(sys.modules, "auto_mas_core.host.utils", utils_mod)
    monkeypatch.setitem(sys.modules, "auto_mas_core.execution_session", exec_mod)
    monkeypatch.setitem(sys.modules, "auto_mas_core", fake)
    # 与 Windows CI 一致：测试环境不安装 opencv-python 时，插件也必须能正常导入。
    monkeypatch.setitem(sys.modules, "cv2", None)
    monkeypatch.syspath_prepend(str(ROOT / "src"))
    existing = {
        name: module
        for name, module in sys.modules.items()
        if name == "bettermas" or name.startswith("bettermas.")
    }
    for name in list(existing):
        sys.modules.pop(name, None)
    try:
        yield importlib.import_module("bettermas.plugin")
    finally:
        for name in list(sys.modules):
            if name == "bettermas" or name.startswith("bettermas."):
                sys.modules.pop(name, None)
        sys.modules.update(existing)


def _worker_enable_stub(plugin_name: str, plugin, services: _FakeServiceRegistry):
    """复刻宿主 worker_entry._enable_worker_plugin 的启用与注册顺序。"""

    asyncio.run(plugin.pre_enable())
    asyncio.run(plugin.on_enable())
    for service_name, method_name in (
        getattr(plugin, "provides_services", None) or {}
    ).items():
        method = getattr(plugin, method_name, None)
        if callable(method):
            services.register(service_name, method, owner=plugin_name)


def _patch_plugin_startup(plugin):
    calls = []

    class _FakeRuntime:
        def attach(self):
            calls.append("attach")

        def has_attach_conflict(self):
            return False

        def is_attached(self):
            return True

        def recover(self, include_input=True):
            calls.append(("recover", include_input))

    class _FakeSignflow:
        def startup_sync(self):
            return {}

    plugin._get_runtime = lambda: _FakeRuntime()
    plugin._start_activity_loop = lambda: calls.append("activity_loop")
    plugin._get_signflow = lambda: _FakeSignflow()
    plugin._start_signflow_loop = lambda: calls.append("signflow_loop")
    plugin._schedule_signflow_trigger = lambda reason: calls.append(("trigger", reason))
    return calls


def test_bettermas_plugin_no_record_worker_on_enable(
    plugin_module, monkeypatch
):
    """无 record 构造 BetterMasPlugin 并调用 on_enable，不应因 plugin_name 抛错。"""
    BetterMasPlugin = plugin_module.BetterMasPlugin
    live_compat = importlib.import_module("bettermas.service_compat")

    # 旧宿主无官方 SignFlow 与官方 OBS 包：旧 worker 仍由 BetterMas 兼容提供服务。
    monkeypatch.setattr(live_compat, "official_signflow_available", lambda *a, **k: False)
    monkeypatch.setattr(live_compat, "_official_obs_replay_installed", lambda: False)
    legacy = BetterMasPlugin(config=None, record=None)
    _patch_plugin_startup(legacy)
    asyncio.run(legacy.on_enable())
    assert legacy.provides_services == {**DECLARED, **RECORDER}

    # 新版 worker：没有 plugin_registry，但官方包存在，直接让出且先装配也不冲突。
    services = _FakeServiceRegistry()
    monkeypatch.setattr(live_compat, "official_signflow_available", lambda *a, **k: True)
    modern = BetterMasPlugin(config=None, record=None)
    modern.bind_services(services)
    _patch_plugin_startup(modern)
    # 复刻 worker_entry：先装配 BetterMas，再装配官方 SignFlow。
    _worker_enable_stub("bettermas", modern, services)
    assert modern.provides_services == RECORDER
    assert BetterMasPlugin.provides_services == RECORDER

    class _OfficialSignflowPlugin:
        provides_services = dict(DECLARED)

        async def pre_enable(self):
            return None

        async def on_enable(self):
            return None

        def skland_roles(self):
            return []

        def skland_progression(self):
            return None

    _worker_enable_stub("signflow", _OfficialSignflowPlugin(), services)
    assert services._owners == {
        "signflow.skland.roles": "signflow",
        "signflow.skland.progression": "signflow",
        "obs.save_replay": "bettermas",
    }


def test_worker_yields_obs_service_when_official_obs_package_installed(
    plugin_module, monkeypatch
):
    """即使测试环境装了官方 OBS 包，无 plugin_registry 的 worker 也应让出。"""
    BetterMasPlugin = plugin_module.BetterMasPlugin
    live_compat = importlib.import_module("bettermas.service_compat")
    monkeypatch.setattr(live_compat, "official_signflow_available", lambda *a, **k: True)
    monkeypatch.setattr(live_compat, "_official_obs_replay_installed", lambda: True)
    services = _FakeServiceRegistry()
    plugin = BetterMasPlugin(config=None, record=None)
    plugin.bind_services(services)
    _patch_plugin_startup(plugin)

    _worker_enable_stub("bettermas", plugin, services)

    assert plugin.provides_services == {}
    assert BetterMasPlugin.provides_services == {}


def test_bettermas_plugin_yields_obs_service_when_legacy_enabled(
    plugin_module, monkeypatch
):
    """旧版 light_recorder 仍启用时插件让出 obs.save_replay 且不启动本地录屏。"""
    BetterMasPlugin = plugin_module.BetterMasPlugin
    live_compat = importlib.import_module("bettermas.service_compat")
    monkeypatch.setattr(live_compat, "official_signflow_available", lambda *a, **k: True)
    monkeypatch.setattr(
        plugin_module,
        "_plugin_registry_records",
        lambda: (
            _record("bettermas", enabled=True),
            _record("light_recorder", enabled=True, provides=RECORDER),
        ),
    )
    plugin = BetterMasPlugin(config=None, record=None)
    plugin.bind_services(_FakeServiceRegistry())
    _patch_plugin_startup(plugin)

    asyncio.run(plugin.on_enable())

    assert plugin.provides_services == {}
    assert plugin._owns_replay_service is False
    assert plugin._replay_service_standby_key == "legacyRecorder"


def test_bettermas_plugin_switches_obs_service_with_official_state(
    plugin_module, monkeypatch
):
    """官方 OBS 停用时 BetterMas 接管录屏，官方启用时动态让出并可再接管。"""
    BetterMasPlugin = plugin_module.BetterMasPlugin
    live_compat = importlib.import_module("bettermas.service_compat")
    monkeypatch.setattr(live_compat, "official_signflow_available", lambda *a, **k: True)
    records = [
        _record("bettermas", enabled=True),
        _record("obs_replay", enabled=False, state="disabled", provides=RECORDER),
    ]
    monkeypatch.setattr(
        plugin_module,
        "_plugin_registry_records",
        lambda: tuple(records),
    )
    services = _FakeServiceRegistry()
    plugin = BetterMasPlugin(config=None, record=None)
    plugin.bind_services(services)
    _patch_plugin_startup(plugin)

    asyncio.run(plugin.on_enable())

    # 官方 OBS 禁用：BetterMas 接管并被宿主登记 obs.save_replay。
    assert plugin.provides_services == RECORDER
    assert plugin._owns_replay_service is True
    assert plugin._replay_service_standby_key == ""
    services.register("obs.save_replay", object(), owner="bettermas")

    # 官方 OBS 开始启用：在它注册服务前，BetterMas 立即释放同名服务。
    records[1].info.enabled = True
    records[1].info.state = "enabling"
    plugin._on_obs_record_changed(
        None, types.SimpleNamespace(field="state", value="enabling")
    )
    assert plugin.provides_services == {}
    assert plugin._owns_replay_service is False
    assert plugin._replay_service_standby_key == "officialObsReplay"
    assert "obs.save_replay" not in services._owners
    services.register("obs.save_replay", object(), owner="obs_replay")
    assert services._owners == {"obs.save_replay": "obs_replay"}

    # 官方 OBS 禁用：宿主先注销官方服务，BetterMas 自动接管并恢复内置录屏。
    records[1].info.enabled = False
    records[1].info.state = "disabled"
    services.unregister("obs.save_replay", owner="obs_replay")
    plugin._on_obs_record_changed(
        None, types.SimpleNamespace(field="state", value="disabled")
    )
    assert plugin.provides_services == RECORDER
    assert plugin._owns_replay_service is True
    assert plugin._replay_service_standby_key == ""
    assert services._owners == {"obs.save_replay": "bettermas"}


def test_service_registry_fallback_without_registry_capability(
    compat, monkeypatch
):
    """宿主只有 get/require 时不应抛错，应返回 None 走可控降级。"""

    class _ResolverOnly:
        def get(self, _name, default=None):
            return default

    monkeypatch.setitem(
        sys.modules,
        "auto_mas_core",
        types.SimpleNamespace(plugin=types.SimpleNamespace()),
    )
    assert compat.resolve_service_registry(_ResolverOnly()) is None


def test_bettermas_plugin_tracks_official_obs_added_after_enable(
    plugin_module, monkeypatch
):
    """先启用 BetterMas、后安装/启用官方 OBS 时也能动态让位并恢复接管。"""
    BetterMasPlugin = plugin_module.BetterMasPlugin
    live_compat = importlib.import_module("bettermas.service_compat")
    monkeypatch.setattr(live_compat, "official_signflow_available", lambda *a, **k: True)
    monkeypatch.setattr(live_compat, "_official_obs_replay_installed", lambda: False)

    class _FakeRecord:
        receivers: list[tuple] = []

        def __init__(self, name, *, enabled, state):
            self.info = types.SimpleNamespace(
                plugin_name=name,
                enabled=enabled,
                state=state,
                source="installed",
            )
            self._plugin_cls = None

        @classmethod
        def connect(cls, receiver, *, phase="runtime", kind=None, group=None, field=None):
            cls.receivers.append((receiver, phase, kind, field))
            return receiver

        @classmethod
        def disconnect(cls, receiver, *, phase="runtime", kind=None, group=None, field=None):
            cls.receivers = [
                item
                for item in cls.receivers
                if not (
                    item[0] is receiver
                    and item[1] == phase
                    and item[2] == kind
                    and item[3] == field
                )
            ]

        def emit_state(self, state: str) -> None:
            self.info.state = state
            event = types.SimpleNamespace(kind="set", field="state", value=state)
            for receiver, phase, kind, field in list(type(self).receivers):
                if phase == "runtime" and kind == "set" and field == "state":
                    receiver(self, event=event)

    class _FakeRegistry:
        def __init__(self, records):
            self.records = list(records)
            self.receivers: dict[tuple, object] = {}

        def values(self):
            return iter(list(self.records))

        def connect(self, receiver, *, phase="runtime", kind=None, **kwargs):
            self.receivers[(phase, kind)] = receiver
            return receiver

        def disconnect(self, receiver, *, phase="runtime", kind=None, **kwargs):
            if self.receivers.get((phase, kind)) is receiver:
                self.receivers.pop((phase, kind), None)

        def _emit(self, kind: str, entry) -> None:
            receiver = self.receivers.get(("runtime", kind))
            if receiver is not None:
                receiver(
                    self,
                    event=types.SimpleNamespace(kind=kind, entry=entry),
                )

        def add(self, record) -> None:
            self.records.append(record)
            self._emit("add", record)

        def remove(self, record) -> None:
            self.records.remove(record)
            self._emit("remove", record)

    records = [_FakeRecord("bettermas", enabled=True, state="enabled")]
    registry = _FakeRegistry(records)
    fake = sys.modules["auto_mas_core"]
    monkeypatch.setattr(fake.Config, "plugin_registry", registry, raising=False)
    services = _FakeServiceRegistry()
    plugin = BetterMasPlugin(config=None, record=None)
    plugin.bind_services(services)
    _patch_plugin_startup(plugin)

    asyncio.run(plugin.on_enable())
    assert plugin.provides_services == RECORDER
    assert plugin._owns_replay_service is True
    services.register("obs.save_replay", plugin.save_replay, owner="bettermas")

    # 安装官方插件（此时默认停用）：BetterMas 保持服务所有权。
    obs = _FakeRecord("obs_replay", enabled=False, state="disabled")
    registry.add(obs)
    assert plugin._owns_replay_service is True
    assert services._owners == {"obs.save_replay": "bettermas"}

    # 之后启用官方 OBS：类级状态订阅生效，在官方注册服务前释放同名服务。
    obs.info.enabled = True
    obs.emit_state("enabling")
    assert plugin._owns_replay_service is False
    assert plugin.provides_services == {}
    assert "obs.save_replay" not in services._owners
    services.register("obs.save_replay", object(), owner="obs_replay")

    # 禁用官方 OBS：宿主注销其服务后 BetterMas 自动接管。
    obs.info.enabled = False
    services.unregister("obs.save_replay", owner="obs_replay")
    obs.emit_state("disabled")
    assert plugin._owns_replay_service is True
    assert plugin.provides_services == RECORDER
    assert services._owners == {"obs.save_replay": "bettermas"}

    # 卸载官方插件记录后仍能稳定接管。
    registry.remove(obs)
    assert plugin._owns_replay_service is True
    plugin._disconnect_replay_watchers()


def test_recorder_fields_migrates_legacy_buffer_and_fps(plugin_module):
    RecorderFields = plugin_module.RecorderFields

    migrated = RecorderFields(Fps=24, BufferSeconds=15)
    assert migrated.Fps == 30
    assert migrated.BufferSeconds == 60
    assert RecorderFields(BufferSeconds=45).BufferSeconds == 60
    assert RecorderFields(BufferSeconds=240).BufferSeconds == 300
    assert RecorderFields(BufferSeconds=300).BufferSeconds == 300
    assert RecorderFields(BufferSeconds=1200).BufferSeconds == 600
    assert RecorderFields().BufferSeconds == 60
    assert RecorderFields().AutoSnapshotOnLogError is True


def test_manifest_binds_settings_and_tools_overview():
    manifest = json.loads(
        (ROOT / "src" / "bettermas" / "ui" / "manifest.json").read_text(
            encoding="utf-8"
        )
    )
    assert set(manifest["pages"]) == {"settings", "overview"}
    assert manifest["bindings"] == [
        {"surface": "settings", "page": "settings"},
        {"surface": "tools", "page": "overview"},
    ]
    assert manifest["pages"]["settings"]["web"]["entry"] == "settings.js"
    assert manifest["pages"]["overview"]["web"] == {
        "entry": "overview.js",
        "panelApi": 2,
        "styles": ["overview.css"],
    }


def test_tools_overview_declares_tool_entry(plugin_module):
    BetterMasPlugin = plugin_module.BetterMasPlugin
    tool_cls = plugin_module.BetterMasTool
    assert issubclass(tool_cls, plugin_module.ToolEntry)
    assert BetterMasPlugin.tool_type_key == "bettermas"
    assert BetterMasPlugin.decl.tool_class is tool_cls


def test_beta5_dependency_range_covers_sdk_version():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    requirement = next(
        Requirement(dep)
        for dep in project["project"]["dependencies"]
        if Requirement(dep).name == "auto-mas-core"
    )
    assert requirement.specifier.contains("5.10.0b1", prereleases=True)
    assert requirement.specifier.contains("5.10.0b5", prereleases=True)
    assert not requirement.specifier.contains("6.0.0")


def test_beta5_plugin_center_keeps_tool_plugin_extension(plugin_module):
    """beta.5 按插件基类判定 isAdapter；BetterMas 仍应归入「扩展」分组。"""
    fake = sys.modules["auto_mas_core"]
    BetterMasPlugin = plugin_module.BetterMasPlugin
    assert issubclass(BetterMasPlugin, plugin_module.ToolPlugin)
    assert not issubclass(
        BetterMasPlugin, (fake.ScriptAdapterPlugin, fake.GameAdapterPlugin)
    )


def test_tools_overview_page_is_read_only(plugin_module):
    ui_dir = ROOT / "src" / "bettermas" / "ui"
    js = (ui_dir / "overview.js").read_text(encoding="utf-8")
    # 只允许一个 GET 读取接口；不包含任何 POST、写配置或触发任务的调用。
    assert "panel.request('GET', '/overview')" in js
    assert "panel.request(" in js and js.count("panel.request(") == 1
    assert "'POST'" not in js and '"POST"' not in js
    assert "/open" not in js and "/signflow/run" not in js
    assert "antd.Switch" not in js and "antd.Input" not in js

    source = (ROOT / "src" / "bettermas" / "plugin.py").read_text(encoding="utf-8")
    overview_decl = source.split('@plugin_route("/overview")', 1)[1].split(
        "@plugin_route(", 1
    )[0]
    assert "async def overview(" in overview_decl
    assert "methods=" not in overview_decl


def test_tools_overview_kanban_stays_clean_and_animated():
    ui_dir = ROOT / "src" / "bettermas" / "ui"
    js = (ui_dir / "overview.js").read_text(encoding="utf-8")
    css = (ui_dir / "overview.css").read_text(encoding="utf-8")
    # 看板卡片不再显示圆形头像徽标、密码/管理员权限标签和已废弃的每日定时标签。
    assert "bmt-kb-avatar" not in js and "bmt-kb-avatar" not in css
    assert "avatarText" not in js and "card.avatar" not in js
    assert "alCredential" not in js and "status.secret" not in js
    assert "tools.kanban.chip.dailyTime" not in js
    # 工具页拖动、落位和数字徽标动效不受系统“减弱动态效果”压制。
    assert "prefers-reduced-motion" not in js and "prefers-reduced-motion" not in css
    assert "reduceMotion" not in js and "motion(" not in js
    assert "duration: 220" in js and "const duration = 230" in js
    # 看板卡片保留标题和标签；列头计数徽标已移除，改为列标签改名按钮与持久化。
    assert "bmt-kb-tags" in js and "bmt-kb-count" not in js and "bmt-kb-count" not in css
    assert "bmt-kb-rename" in js and "bmt-kb-col-rename-input" in css
    assert "COLUMN_NAMES_KEY" in js and "tools.kanban.renameHint" in js
    # 列背景按实际卡片数量自适应，不再固定为默认三张卡的高度。
    assert "min-height: 256px" not in css and "min-height: 96px" not in css
    assert "align-items: start;" in css
    # 游戏社区签到展示已启用社区。
    assert "sf.communities" in js and "tools.kanban.chip.noCommunity" in js
    # 评审回归：输入法组词保护、触屏待定阶段不拦截滚动、拖拽边缘自动滚动。
    assert "event.isComposing" in js and "event.keyCode === 229" in js
    assert "待定阶段不调用 preventDefault" in js
    assert "startAutoScroll" in js and "AUTO_SCROLL_EDGE" in js
    assert "stopAutoScroll" in js
    settings_js = (ui_dir / "settings.js").read_text(encoding="utf-8")
    assert "focusExpandResolve" in settings_js


def test_qq_unconfigured_empty_state_and_notify_navigation():
    js = (ROOT / "src" / "bettermas" / "ui" / "settings.js").read_text(encoding="utf-8")
    assert "function openHostNotifySettings()" in js
    assert "#/settings?tab=notify" in js
    assert "dataKey === 'notify'" in js
    assert "kind: 'qqbot'" in js
    assert "settings.qqbot.emptyTitle" in js
    assert (
        "qqBot.loaded && qqBot.supported && (!qqBot.hostEnabled || !qqBot.hostBound)"
        in js
    )
    assert "onAction: openHostNotifySettings" in js
    i18n_dir = ROOT / "src" / "bettermas" / "i18n"
    for name in ("zh-CN", "en-US", "ja-JP"):
        locale = json.loads((i18n_dir / f"{name}.json").read_text(encoding="utf-8"))
        for key in (
            "plugins.bettermas.config.settings.qqbot.emptyTitle",
            "plugins.bettermas.config.settings.qqbot.emptyDesc",
            "plugins.bettermas.config.settings.qqbot.emptyAction",
        ):
            assert locale.get(key)


def test_qq_notify_navigation_waits_for_delayed_route_and_tab():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for notify tab DOM fallback regression")
    script = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[1], 'utf8');
const start = src.indexOf('let hostNotifyWatchCleanup = null');
const end = src.indexOf('\n  function versionLine', start);
if (start < 0 || end < 0) throw new Error('notify navigation helper not found');
let routeHash = '#/plugins/bettermas';
let pendingHash = '';
let allowRoute = false;
let tabs = [];
let tabClick = 0;
let interval = null;
let intervalMs = 0;
const timeouts = [];
const fakeBtn = { click: () => { tabClick += 1; } };
function makeTab() {
  return {
    getAttribute: name => (name === 'data-node-key' ? 'notify' : ''),
    dataset: { nodeKey: 'notify' },
    querySelector: sel => (sel === '.ant-tabs-tab-btn' ? fakeBtn : null),
    classList: { contains: cls => cls === 'ant-tabs-tab-active' ? tabClick > 0 : false },
    isConnected: true,
    click: () => { tabClick += 1; },
  };
}
global.window = {
  location: {
    get hash() { return routeHash; },
    set hash(value) {
      pendingHash = value;
      if (allowRoute) routeHash = value;
    },
  },
  setTimeout: (fn, ms) => { timeouts.push({ fn, ms }); },
  setInterval: (fn, ms) => { interval = fn; intervalMs = ms; return 1; },
  clearInterval: () => { interval = null; },
};
global.document = {
  body: {},
  querySelectorAll: () => ({ forEach: cb => tabs.forEach(cb) }),
};
require('vm').runInThisContext(src.slice(start, end) + '; openHostNotifySettings();');
if (pendingHash !== '#/settings?tab=notify') throw new Error('route hash not requested');
for (const timeout of timeouts.splice(0)) {
  if (timeout.ms <= 30) timeout.fn();
}
if (!interval) throw new Error('watcher did not start while route was delayed');
if (intervalMs <= 0) throw new Error('invalid interval');
// Simulate a leave-confirm modal delaying navigation by more than 10 seconds.
for (let i = 0; i < 120; i += 1) interval();
if (!interval) throw new Error('watcher gave up while leave confirmation was pending');
allowRoute = true;
routeHash = pendingHash;
tabs = [makeTab()];
interval();
if (tabClick < 1) throw new Error('notify tab was not clicked after page mounted');
if (interval !== null) throw new Error('watcher was not cleaned up after selecting notify');
console.log('ok');
"""
    result = subprocess.run(
        [node, "-e", script, str(ROOT / "src" / "bettermas" / "ui" / "settings.js")],
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr or result.stdout


def test_i18n_locales_share_the_same_keys():
    i18n_dir = ROOT / "src" / "bettermas" / "i18n"
    locales = {
        name: json.loads((i18n_dir / f"{name}.json").read_text(encoding="utf-8"))
        for name in ("zh-CN", "en-US", "ja-JP")
    }
    base = set(locales["zh-CN"])
    assert set(locales["en-US"]) == base
    assert set(locales["ja-JP"]) == base


def test_overview_payload_aggregates_readonly_status(plugin_module, monkeypatch):
    BetterMasPlugin = plugin_module.BetterMasPlugin
    plugin = BetterMasPlugin(config=None, record=None)

    monkeypatch.setattr(plugin_module, "_plugin_version", lambda: "0.4.6")
    monkeypatch.setattr(
        plugin_module,
        "_status_payload",
        lambda: {
            "enabled": True,
            "userName": "Player",
            "domain": "PC",
            "currentUserName": "Player",
            "currentDomain": "PC",
            "secretSaved": True,
            "legacyPassword": False,
            "exeExists": True,
            "error": "",
        },
    )
    monkeypatch.setattr(
        plugin,
        "_runtime_status",
        lambda: {
            "active": True,
            "hooks": {"attached": ["task"], "errors": ["hook warn"]},
            "config": {
                "fixedResolution": True,
                "rules": [{"script": "m7a", "width": 1920, "height": 1080}],
                "ruleErrors": [],
                "restoreResolutionAfterTask": True,
                "imeEnabled": True,
                "imeLockEnglish": True,
                "imeRestoreAfterTask": False,
            },
        },
    )
    monkeypatch.setattr(
        plugin,
        "_activity_view",
        lambda: {
            "enabled": True,
            "autoSync": True,
            "games": ["sra"],
            "summary": {
                "total": 5,
                "ongoing": 2,
                "ending": 1,
                "upcoming": 1,
                "ended": 1,
            },
            "sync": {
                "lastAt": "2026-12-27T01:30:00+08:00",
                "ok": True,
                "message": "",
                "failedGames": [],
            },
        },
    )
    monkeypatch.setattr(
        plugin,
        "_log_summary_payload",
        lambda: {
            "enabled": True,
            "days": 7,
            "lastScanAt": "2026-12-27T01:20:00+08:00",
            "totals": {"entries": 12, "materials": 3, "qty": 40},
            "sources": [{"software": "m7a"}],
            "materials": [
                {"name": "信用点", "qty": 20},
                {"name": "星琼", "qty": 20},
            ],
        },
    )

    class _FakeSignflow:
        async def snapshot(self):
            return {
                "enabled": True,
                "dailyTime": "04:05",
                "autoOnStartup": True,
                "autoOnScriptRun": False,
                "miyousheCoin": False,
                "kuroCoin": True,
                "taygedoCoin": False,
                "nextDueIn": 3600.0,
                "gameOptions": [
                    {"provider": "miyoushe", "key": "miyoushe:hk4e_cn", "name": "原神"},
                    {"provider": "skland", "key": "skland:arknights", "name": "明日方舟"},
                    {"provider": "kuro", "key": "kuro:2", "name": "鸣潮"},
                    {"provider": "taygedo", "key": "taygedo:1256", "name": "幻塔"},
                ],
                "summary": {
                    "total": 2,
                    "pending": 1,
                    "running": 0,
                    "waiting": 0,
                    "done": 1,
                    "failed": 0,
                    "blocked": 0,
                },
            }

        def accounts_public(self):
            return [
                {
                    "uid": "a",
                    "name": "主账号",
                    "enabled": True,
                    "tokens": {
                        "MiyousheToken": True,
                        "SklandToken": True,
                        "KuroToken": True,
                        "TaygedoToken": True,
                    },
                    "gameSwitches": {
                        "miyoushe:hk4e_cn": False,
                        "skland:arknights": True,
                        "kuro:2": False,
                        "taygedo:1256": False,
                    },
                },
                {
                    "uid": "b",
                    "name": "备用",
                    "enabled": False,
                    "tokens": {"KuroToken": True, "TaygedoToken": True},
                },
            ]

    monkeypatch.setattr(plugin, "_get_signflow", lambda: _FakeSignflow())

    payload = asyncio.run(plugin._overview_payload())

    assert payload["version"] == "0.4.6"
    assert payload["errors"] == []
    assert payload["autoLogin"]["userName"] == "Player"
    assert payload["runtime"]["active"] is True
    assert payload["runtime"]["ruleCount"] == 1
    assert payload["runtime"]["hookErrors"] == ["hook warn"]
    assert payload["activity"]["games"] == [
        plugin_module.activity_calendar.game_label("sra")
    ]
    assert payload["activity"]["summary"]["ongoing"] == 2
    assert payload["log"]["entries"] == 12
    assert payload["log"]["topMaterials"][0] == {"name": "信用点", "qty": 20}
    assert payload["signflow"]["accounts"] == 2
    assert payload["signflow"]["enabledAccounts"] == 1
    # 只展示真正有启用游戏或社区币任务的社区：关闭的米游社、塔吉多不出现。
    assert payload["signflow"]["communities"] == ["skland", "kuro"]
    assert payload["signflow"]["summary"]["done"] == 1
    assert payload["signflow"]["nextDueIn"] == 3600.0
    # 只读总览不暴露文件路径或密码等敏感字段。
    assert "exePath" not in payload["autoLogin"]
    assert "journalPath" not in payload["runtime"]


def test_overview_payload_marks_failed_sections(plugin_module, monkeypatch):
    BetterMasPlugin = plugin_module.BetterMasPlugin
    plugin = BetterMasPlugin(config=None, record=None)

    monkeypatch.setattr(plugin_module, "_plugin_version", lambda: "0.4.6")
    monkeypatch.setattr(plugin_module, "_status_payload", lambda: (_ for _ in ()).throw(RuntimeError("winlogon denied")))
    monkeypatch.setattr(plugin, "_runtime_status", lambda: {"active": False, "hooks": {}, "config": {}})
    monkeypatch.setattr(plugin, "_activity_view", lambda: (_ for _ in ()).throw(RuntimeError("store broken")))
    monkeypatch.setattr(plugin, "_log_summary_payload", lambda: (_ for _ in ()).throw(RuntimeError("scan failed")))

    class _BrokenSignflow:
        async def snapshot(self):
            raise RuntimeError("signflow failed")

    monkeypatch.setattr(plugin, "_get_signflow", lambda: _BrokenSignflow())

    payload = asyncio.run(plugin._overview_payload())

    assert payload["errors"] == ["autoLogin", "activity", "log", "signflow"]
    assert payload["autoLogin"]["enabled"] is False
    assert "winlogon denied" in payload["autoLogin"]["error"]
    assert payload["activity"]["summary"]["total"] == 0
    assert payload["log"]["entries"] == 0
    assert payload["signflow"]["summary"]["total"] == 0


def test_expand_arrow_single_rule_and_reduced_motion():
    css = (ROOT / "src" / "bettermas" / "ui" / "settings.css").read_text(
        encoding="utf-8"
    )
    js = (ROOT / "src" / "bettermas" / "ui" / "settings.js").read_text(
        encoding="utf-8"
    )
    assert ".bettermas-expand-icon.is-expanded" not in css
    assert "bettermas-page-enter var(--bm-dur-component) var(--bm-ease-enter)" in css
    assert "bettermas-empty-in var(--bm-dur-component) var(--bm-ease-enter)" in css
    assert (
        "transition: transform var(--bm-dur-short) var(--bm-ease-standard);" in css
    )
    # BetterMas 设置页动效属于界面反馈：即使系统开启“减弱动态效果”也不压成 0.01ms。
    assert "prefers-reduced-motion: reduce" not in css
    assert "transition-duration: 0.01ms !important;" not in css
    assert "prefers-reduced-motion" not in js
    assert "class: ['bettermas-expand-icon'" not in js
    # 展开箭头统一用同一写法：活动日历 / 自动登录 / QQ 机器人三张卡片。
    assert js.count("icon: h(icons.DownOutlined, { class: 'bettermas-expand-icon' })") == 3


def test_plugin_module_uses_safe_service_helpers():
    source = (ROOT / "src" / "bettermas" / "plugin.py").read_text(encoding="utf-8")
    assert "plugin_name=self.plugin_name" not in source
    assert "plugin_name_or_default(self)" in source
    assert "BetterMasPlugin.provides_services = initial_provided_services(" in source
    assert "type(self).provides_services = dict(resolved)" in source
