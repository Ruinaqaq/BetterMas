"""跨插件服务让位规则：避免与新版官方 SignFlow 重名。

AUTO-MAS 的插件服务注册表不允许不同所有者注册同名服务，而且注册发生在
``on_enable()`` 之后。因此 BetterMas 不能只看“此刻是否已被占用”——如果
BetterMas 先启用、官方 SignFlow 后启用，冲突会转移到官方插件身上。

规则：
- 注册表中只要存在官方 ``signflow`` 插件（无论当前启用还是停用），
  ``signflow.*`` 服务都由官方插件独占，BetterMas 不声明这些服务；
- 其他已加载插件声明了同名服务时同样让出；
- 其余情况下，若服务解析器已能查到同名服务，也让出；
- 服务解析器查询抛异常时按“已占用”处理并记录 warning，不再继续冒险注册。
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from typing import Any

OFFICIAL_SIGNFLOW_PLUGIN = "signflow"

logger = logging.getLogger("bettermas")


def resolve_provided_services(
    declared: Mapping[str, str],
    services: Any = None,
    plugin_registry: Iterable[Any] | None = None,
    *,
    plugin_name: str = "bettermas",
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
        if occupied:
            available.pop(service_name, None)
    return available