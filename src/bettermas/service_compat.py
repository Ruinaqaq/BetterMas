"""跨插件服务让位规则：避免与官方插件重名。

AUTO-MAS 的插件服务注册表不允许不同所有者注册同名服务，而且注册发生在
``on_enable()`` 之后。因此 BetterMas 不能只看“此刻是否已被占用”——如果
BetterMas 先启用、官方插件后启用，冲突会转移到官方插件身上。

规则：
- 注册表中只要存在官方 ``signflow`` 插件（无论当前启用还是停用），
  ``signflow.*`` 服务都由官方插件独占，BetterMas 不声明这些服务；
- 官方 ``obs_replay``（OBS 失败回放）插件**启用或正在切换**时，
  ``obs.save_replay`` 由官方插件独占：BetterMas 不声明该服务也不启动
  本地录屏；官方插件停用后，BetterMas 接管该服务并启用内置录屏；
- worker 子执行器没有插件注册表时，为防与已安装官方包争抢，仍按安装状态
  让出 ``obs.save_replay``；
- 旧版 ``light_recorder`` 仅剩停用记录时不妨碍 BetterMas 接管
  ``obs.save_replay``；若旧插件仍启用（或状态未知），该服务仍归旧插件，
  BetterMas 让出并避免启动本地录屏形成双录屏；
- 其他已加载插件声明了同名服务时同样让出；
- 其余情况下，若服务解析器已能查到同名服务，也让出（自己已注册的服务除外）；
- 服务解析器查询抛异常时按“已占用”处理并记录 warning，不再继续冒险注册。
"""

from __future__ import annotations

import importlib.util
import logging
from collections.abc import Iterable, Mapping
from typing import Any

OFFICIAL_SIGNFLOW_PLUGIN = "signflow"
OFFICIAL_OBS_REPLAY_PLUGIN = "obs_replay"
OFFICIAL_OBS_REPLAY_PACKAGE = "auto_mas_obs_replay"
OBS_REPLAY_SERVICE = "obs.save_replay"
# 旧版独立「失败录屏」插件已并入 BetterMas：其本地目录记录在停用后仍留在
# 注册表中，不再允许它挡住 BetterMas 的 obs.save_replay；若它仍在运行并
# 占用服务，下面查询服务解析器时仍会让出。
LEGACY_RECORDER_PLUGIN = "light_recorder"
PLUGIN_NAME_FALLBACK = "bettermas"
OBS_REPLAY_ACTIVE_STATES = frozenset(
    {"enabled", "enabling", "reloading", "disabling"}
)

logger = logging.getLogger("bettermas")


def _official_signflow_installed() -> bool:
    """环境中是否已安装官方 ``signflow`` 包（不导入包本体）。"""

    try:
        return importlib.util.find_spec(OFFICIAL_SIGNFLOW_PLUGIN) is not None
    except (ImportError, ValueError):
        return False


def _official_obs_replay_installed() -> bool:
    """环境中是否已安装官方 OBS 失败回放包 ``auto_mas_obs_replay``。"""

    try:
        return importlib.util.find_spec(OFFICIAL_OBS_REPLAY_PACKAGE) is not None
    except (ImportError, ValueError):
        return False


def _state_text(value: Any) -> str:
    """把宿主 PluginState 枚举或字符串统一转成小写状态名。"""
    return str(getattr(value, "value", value) or "").strip().lower()


def official_obs_replay_active(
    plugin_registry: Iterable[Any] | None = None,
    *,
    state_override: Any = None,
) -> bool:
    """官方 OBS 失败回放插件当前是否启用或处于启停切换中。

    主进程按注册表记录的状态判断：官方插件停用时返回 False，让 BetterMas
    接管 ``obs.save_replay``；官方插件启用/启用中/重载中/停用中时返回 True，
    BetterMas 让出服务。旧版记录没有 ``state`` 字段时回退到 ``enabled``。
    """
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
    """取得宿主真实的服务注册表，供运行期在官方 OBS 启停时切换服务归属。"""
    candidates: list[Any] = []
    if services is not None:
        candidates.append(services)
        candidates.append(getattr(services, "_registry", None))
    try:
        from auto_mas_core import plugin as plugin_sdk

        candidates.append(getattr(plugin_sdk, "services", None))
    except Exception:  # noqa: BLE001 - 旧宿主/worker 没有 SDK 注册表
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
    """查询服务当前所有者；宿主不支持或被弱引用回收时返回 None。"""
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


def official_obs_replay_available(
    plugin_registry: Iterable[Any] | None = None,
    *,
    installed: bool | None = None,
) -> bool:
    """官方 OBS 失败回放插件是否存在。

    主进程可读取插件注册表，worker 子执行器没有 ``plugin_registry``，按环境
    中是否已安装官方 ``auto_mas_obs_replay`` 包判断。任一来源为真即视为官方
    插件存在，由官方独占 ``obs.save_replay``，保证两个插件无论启用顺序都能
    共存而不是在注册同名服务时失败。
    """

    for record in tuple(plugin_registry or ()):
        info = getattr(record, "info", None)
        if (
            str(getattr(info, "plugin_name", "") or "")
            == OFFICIAL_OBS_REPLAY_PLUGIN
        ):
            return True
    if installed is None:
        installed = _official_obs_replay_installed()
    return bool(installed)


def official_signflow_available(
    plugin_registry: Iterable[Any] | None = None,
    *,
    installed: bool | None = None,
) -> bool:
    """官方 SignFlow 是否存在。

    主进程可以看插件注册表；worker 子执行器的配置没有 ``plugin_registry``，
    只能按运行环境里是否安装了官方 ``signflow`` 包判断。任一来源为真即视为
    官方存在，由官方独占 ``signflow.*`` 服务。
    """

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
    """决定插件类级 ``provides_services`` 是否向宿主声明。

    宿主在主进程收集 worker 的服务插件时读的是**类属性**而不是实例属性，
    因此官方插件存在时必须在类级就不再声明同名服务；否则
    ``collect_service_plugins()`` 可能把 BetterMas 选成服务提供者，worker
    内又会与官方插件争抢同名服务。
    """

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
    """安全读取插件名；worker 中未传 record 时宿主属性会抛 RuntimeError。"""

    try:
        name = getattr(plugin, "plugin_name", "")
    except Exception:  # noqa: BLE001 - 无 record 的 worker 实例没有可用插件名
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
    """按插件注册表与运行时服务表裁剪 BetterMas 实际声明的服务。

    Args:
        declared: BetterMas 类上声明的原始 ``provides_services`` 映射。
        services: 宿主绑定的服务解析器；缺失表示旧版宿主没有该能力。
        plugin_registry: ``Config.plugin_registry.values()`` 的记录集合。
        plugin_name: 当前插件名，用于跳过自身注册记录。

    Returns:
        仍然由 BetterMas 提供的服务名到方法名映射。
    """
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
            # 官方 SignFlow 是 signflow.* 的标准所有者；即使它当前停用或正在
            # 等待启用，BetterMas 也始终让出，避免用户在运行时启用/重载它时冲突。
            for service_name in list(available):
                if service_name.startswith("signflow."):
                    available.pop(service_name, None)
            continue
        if other_name == OFFICIAL_OBS_REPLAY_PLUGIN:
            # 官方 OBS 失败回放插件启用/切换中时让出；官方停用时由 BetterMas
            # 接管 obs.save_replay，并监听状态变化在切换前释放服务。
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
                # 仅剩停用记录时不再挡路，BetterMas 可以安全接管 obs.save_replay。
                continue
            # 旧插件仍启用 / 状态未知：obs.save_replay 仍归旧插件，BetterMas 让出，
            # 避免后启用的旧插件与 BetterMas 注册同名服务冲突或形成双录屏。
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
        except Exception as error:  # noqa: BLE001 - 宿主异常不能放行冲突注册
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
