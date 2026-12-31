from __future__ import annotations

import importlib.util
import logging
from collections.abc import Iterable, Mapping
from typing import Any

OFFICIAL_SIGNFLOW_PLUGIN = "signflow"
OFFICIAL_OBS_REPLAY_PLUGIN = "obs_replay"
OFFICIAL_OBS_REPLAY_PACKAGE = "auto_mas_obs_replay"
OBS_REPLAY_SERVICE = "obs.save_replay"
LEGACY_RECORDER_PLUGIN = "light_recorder"
PLUGIN_NAME_FALLBACK = "bettermas"
OBS_REPLAY_ACTIVE_STATES = frozenset(
    {"enabled", "enabling", "reloading", "disabling"}
)

logger = logging.getLogger("bettermas")

def _official_signflow_installed() -> bool:

    try:
        return importlib.util.find_spec(OFFICIAL_SIGNFLOW_PLUGIN) is not None
    except (ImportError, ValueError):
        return False

def _official_obs_replay_installed() -> bool:

    try:
        return importlib.util.find_spec(OFFICIAL_OBS_REPLAY_PACKAGE) is not None
    except (ImportError, ValueError):
        return False

def _state_text(value: Any) -> str:
    return str(getattr(value, "value", value) or "").strip().lower()

def official_obs_replay_active(
    plugin_registry: Iterable[Any] | None = None,
    *,
    state_override: Any = None,
) -> bool:
    if state_override is not None:
        return _state_text(state_override) in OBS_REPLAY_ACTIVE_STATES
    for record in tuple(plugin_registry or ()):
        info = getattr(record, "info", None)
        if (
            str(getattr(info, "plugin_name", "") or "")
            != OFFICIAL_OBS_REPLAY_PLUGIN
        ):
            continue
        state = getattr(info, "state", None)
        if state is not None and _state_text(state):
            return _state_text(state) in OBS_REPLAY_ACTIVE_STATES
        enabled = getattr(info, "enabled", None)
        if enabled is not None:
            return bool(enabled)
        return True
    return False

def resolve_service_registry(services: Any = None) -> Any:
    candidates: list[Any] = []
    if services is not None:
        candidates.append(services)
        candidates.append(getattr(services, "_registry", None))
    try:
        from auto_mas_core import plugin as plugin_sdk

        candidates.append(getattr(plugin_sdk, "services", None))
    except Exception:  # noqa: BLE001
        pass
    for registry in candidates:
        if registry is None:
            continue
        if callable(getattr(registry, "register", None)) and callable(
            getattr(registry, "unregister", None)
        ):
            return registry
    return None

def service_owner(services: Any, service_name: str) -> str | None:
    if services is None:
        return None
    registry = getattr(services, "_registry", None) or services
    lister = getattr(registry, "list_services", None)
    if not callable(lister):
        return None
    try:
        owners = lister()
    except Exception:  # noqa: BLE001
        return None
    if isinstance(owners, Mapping):
        owner = owners.get(service_name)
        return str(owner) if owner else None
    return None

def official_signflow_available(
    plugin_registry: Iterable[Any] | None = None,
    *,
    installed: bool | None = None,
) -> bool:

    for record in tuple(plugin_registry or ()):
        info = getattr(record, "info", None)
        if str(getattr(info, "plugin_name", "") or "") == OFFICIAL_SIGNFLOW_PLUGIN:
            return True
    if installed is None:
        installed = _official_signflow_installed()
    return bool(installed)

def initial_provided_services(
    declared: Mapping[str, str],
    plugin_registry: Iterable[Any] | None = None,
    *,
    official_installed: bool | None = None,
    obs_replay_installed: bool | None = None,
    obs_active_override: bool | None = None,
) -> dict[str, str]:

    available = dict(declared)
    if not available:
        return available
    records = tuple(plugin_registry or ())
    if official_signflow_available(records, installed=official_installed):
        available = {
            service_name: method_name
            for service_name, method_name in available.items()
            if not service_name.startswith("signflow.")
        }
    if obs_active_override is not None:
        obs_blocked = obs_active_override
    elif records:
        obs_blocked = official_obs_replay_active(records)
    else:
        installed = (
            _official_obs_replay_installed()
            if obs_replay_installed is None
            else obs_replay_installed
        )
        obs_blocked = bool(installed)
    if obs_blocked:
        available.pop(OBS_REPLAY_SERVICE, None)
    return available

def plugin_name_or_default(
    plugin: Any, default: str = PLUGIN_NAME_FALLBACK
) -> str:

    try:
        name = getattr(plugin, "plugin_name", "")
    except Exception:  # noqa: BLE001
        return default
    text = str(name or "").strip()
    return text or default

def resolve_provided_services(
    declared: Mapping[str, str],
    services: Any = None,
    plugin_registry: Iterable[Any] | None = None,
    *,
    plugin_name: str = "bettermas",
    obs_active_override: bool | None = None,
) -> dict[str, str]:
    available = dict(declared)
    if not available:
        return available

    records = tuple(plugin_registry or ())
    for record in records:
        info = getattr(record, "info", None)
        other_name = str(getattr(info, "plugin_name", "") or "")
        if not other_name or other_name == plugin_name:
            continue
        if other_name == OFFICIAL_SIGNFLOW_PLUGIN:
            for service_name in list(available):
                if service_name.startswith("signflow."):
                    available.pop(service_name, None)
            continue
        if other_name == OFFICIAL_OBS_REPLAY_PLUGIN:
            active = (
                obs_active_override
                if obs_active_override is not None
                else official_obs_replay_active((record,))
            )
            if active:
                available.pop(OBS_REPLAY_SERVICE, None)
            continue
        if other_name == LEGACY_RECORDER_PLUGIN:
            info = getattr(record, "info", None)
            enabled = getattr(info, "enabled", None)
            if enabled is None:
                enabled = getattr(record, "enabled", None)
            if enabled is False:
                continue
            available.pop(OBS_REPLAY_SERVICE, None)
            continue
        other_cls = getattr(record, "_plugin_cls", None)
        other_provides = getattr(other_cls, "provides_services", None) or ()
        for service_name in list(available):
            if service_name in other_provides:
                available.pop(service_name, None)

    if services is None:
        logger.debug("bettermas: 宿主未提供服务解析器，仅按插件注册表决定让位")
        return available

    for service_name in list(available):
        try:
            occupied = services.get(service_name) is not None
        except Exception as error:  # noqa: BLE001
            logger.warning(
                "bettermas: 查询服务 %s 占用状态失败，跳过提供该服务: %s",
                service_name,
                error,
            )
            available.pop(service_name, None)
            continue
        if occupied and service_owner(services, service_name) != plugin_name:
            available.pop(service_name, None)
    return available
