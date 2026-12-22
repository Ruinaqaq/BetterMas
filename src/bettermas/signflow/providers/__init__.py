"""signflow 平台 Provider 包。"""

from __future__ import annotations

from .base import (
    PROVIDERS,
    Provider,
    ProviderContext,
    clear_providers,
    get_provider,
    iter_providers,
    register_provider,
    unregister_provider,
)


def builtin_providers() -> list[Provider]:
    """返回内置的真实平台 Provider 实例（延迟导入避免无谓依赖加载）。"""

    from .cloud_genshin import CloudGenshinProvider
    from .cloud_starrail import CloudStarrailProvider
    from .kuro import KuroProvider
    from .miyoushe import MiyousheProvider
    from .skland import SklandProvider
    from .taygedo import TaygedoProvider

    return [
        MiyousheProvider(),
        SklandProvider(),
        KuroProvider(),
        TaygedoProvider(),
        CloudGenshinProvider(),
        CloudStarrailProvider(),
    ]


__all__ = [
    "PROVIDERS",
    "Provider",
    "ProviderContext",
    "builtin_providers",
    "clear_providers",
    "get_provider",
    "iter_providers",
    "register_provider",
    "unregister_provider",
]