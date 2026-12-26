"""AUTO-MAS 5.10 / 官方 SignFlow 共存与新版设置页动效回归测试。"""

from __future__ import annotations

import asyncio
import importlib
import importlib.util
import json
import logging
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
COMPAT_PATH = ROOT / "src" / "bettermas" / "service_compat.py"
DECLARED = {
    "signflow.skland.roles": "skland_roles",
    "signflow.skland.progression": "skland_progression",
}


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

    def unregister_owner(self, owner: str) -> None:
        for name in [n for n, o in self._owners.items() if o == owner]:
            self._services.pop(name, None)
            self._owners.pop(name, None)

    def get(self, name: str, default: object = None) -> object:
        return self._services.get(name, default)


def _record(
    plugin_name: str,
    *,
    enabled: bool = True,
    provides: dict[str, str] | None = None,
) -> types.SimpleNamespace:
    info = types.SimpleNamespace(
        plugin_name=plugin_name,
        enabled=enabled,
        source="installed",
    )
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

    fake.Config = types.SimpleNamespace()
    fake.BasePlugin = BasePlugin
    fake.ConfigGroup = ConfigGroup
    fake.PluginConfig = PluginConfig
    fake.UiVisibility = UiVisibility
    fake.plugin_route = plugin_route
    fake.ui = ui

    monkeypatch.setitem(sys.modules, "auto_mas_core", fake)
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

    # 旧宿主无官方 SignFlow：旧 worker 仍由 BetterMas 兼容提供服务。
    monkeypatch.setattr(live_compat, "official_signflow_available", lambda *a, **k: False)
    legacy = BetterMasPlugin(config=None, record=None)
    _patch_plugin_startup(legacy)
    asyncio.run(legacy.on_enable())
    assert legacy.provides_services == DECLARED

    # 新版 worker：没有 plugin_registry，但官方包存在，直接让出且先装配也不冲突。
    services = _FakeServiceRegistry()
    monkeypatch.setattr(live_compat, "official_signflow_available", lambda *a, **k: True)
    modern = BetterMasPlugin(config=None, record=None)
    modern.bind_services(services)
    _patch_plugin_startup(modern)
    # 复刻 worker_entry：先装配 BetterMas，再装配官方 SignFlow。
    _worker_enable_stub("bettermas", modern, services)
    assert modern.provides_services == {}
    assert BetterMasPlugin.provides_services == {}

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
    }


def test_manifest_only_binds_settings_surface():
    manifest = json.loads(
        (ROOT / "src" / "bettermas" / "ui" / "manifest.json").read_text(
            encoding="utf-8"
        )
    )
    assert set(manifest["pages"]) == {"settings"}
    assert manifest["bindings"] == [{"surface": "settings", "page": "settings"}]
    assert manifest["pages"]["settings"]["web"]["entry"] == "settings.js"


def test_expand_arrow_single_rule_and_reduced_motion():
    css = (ROOT / "src" / "bettermas" / "ui" / "settings.css").read_text(
        encoding="utf-8"
    )
    js = (ROOT / "src" / "bettermas" / "ui" / "settings.js").read_text(
        encoding="utf-8"
    )
    assert ".bettermas-expand-icon.is-expanded" not in css
    assert "bettermas-page-enter var(--bm-dur-component) var(--bm-ease-standard)" in css
    assert "bettermas-empty-in var(--bm-dur-component) var(--bm-ease-standard)" in css
    assert (
        "transition: transform var(--bm-dur-short) var(--bm-ease-standard);" in css
    )
    assert "transform: none !important;" in css
    assert "class: ['bettermas-expand-icon'" not in js
    assert js.count("icon: h(icons.DownOutlined, { class: 'bettermas-expand-icon' })") == 2


def test_plugin_module_uses_safe_service_helpers():
    source = (ROOT / "src" / "bettermas" / "plugin.py").read_text(encoding="utf-8")
    assert "plugin_name=self.plugin_name" not in source
    assert "plugin_name_or_default(self)" in source
    assert "BetterMasPlugin.provides_services = initial_provided_services(" in source
    assert "type(self).provides_services = dict(resolved)" in source
