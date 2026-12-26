"""AUTO-MAS 5.10 / 官方 SignFlow 共存与新版设置页动效回归测试。"""

from __future__ import annotations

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
    assert "transform: none !important;" in css
    assert "class: ['bettermas-expand-icon'" not in js
    assert js.count("icon: h(icons.DownOutlined, { class: 'bettermas-expand-icon' })") == 2