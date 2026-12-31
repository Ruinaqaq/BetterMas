"""插件热重载后主动让宿主重算词表快照。

AUTO-MAS 宿主的 ``PluginResourceManager``（``app/core/i18n.py``）只在收到
``/api/i18n/locales`` 或 ``/api/i18n/messages`` 请求时才比对词表文件签名并重算快照，
只有重算后修订号变化才会通过 WebSocket 广播 ``i18n.updated``。插件文件被覆盖并热重载
时没有任何人触发这次重算，前端仍持有旧快照：新增的 zh-CN 词条查不到，于是回退到
en-US 显示英文，甚至直接露出裸 key。

在 ``on_enable``（首次启用与热重载都会走到）里调用一次宿主 ``get_locales()``，让宿主
立刻发现文件已更新、重建快照并广播新修订号，前端词表随之整批刷新，中文界面不再需要
人工调接口或强制刷新。
"""

from __future__ import annotations

import inspect
import logging
from typing import Any

logger = logging.getLogger("bettermas")


async def _call_get_locales(resources: Any) -> bool:
    """调用宿主的 get_locales（同步或异步实现均可），失败只记日志不抛出。"""
    for name in ("get_locales", "getLocales"):
        getter = getattr(resources, name, None)
        if not callable(getter):
            continue
        try:
            result = getter()
            if inspect.isawaitable(result):
                await result
        except Exception:
            logger.debug("bettermas: 刷新宿主词表快照失败", exc_info=True)
            return False
        return True
    return False


async def refresh_host_i18n() -> bool:
    """请求宿主立即重算词表快照；宿主模块不可用或调用失败时安静返回 False。"""
    try:
        from app.core.i18n import PluginResources  # type: ignore[import-not-found]
    except Exception:
        logger.debug("bettermas: 当前环境没有宿主词表管理器，跳过词表快照刷新", exc_info=True)
        return False
    return await _call_get_locales(PluginResources)
