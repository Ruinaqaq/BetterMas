"""signflow 平台协议 Provider 接口与注册表。

每个平台（米游社、森空岛、库街区、塔吉多等）实现 :class:`Provider` 并调用
:func:`register_provider`；插件启动时通过 ``providers.builtin_providers()``
注册内置的真实平台协议（当前已接入米游社）。

约定：

- ``build_targets(account)``：把一个账号展开成该平台下的调度 target（``id`` 必须全局唯一，
  推荐 ``f"{uid}:{provider}"``；账号没有该平台凭据时返回空列表 / 跳过）；
- ``sign(ctx)``：执行签到，返回 :class:`~bettermas.signflow.state.Outcome`（逐游戏结果）；
  失败时抛 :class:`~bettermas.signflow.state.SignError` 让引擎按错误码迁移状态；
- Provider 只负责协议、签名、平台响应解析与风控语义判断，不直接改账本。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from ..accounts import AccountRecord
from ..state import Outcome, Target


@dataclass(slots=True)
class ProviderContext:
    """调用 ``Provider.sign`` 时传入的上下文。

    回调由服务层提供，Provider 只负责调用，不直接读写账号库文件：
    - ``update_token(field, value)``：凭据刷新后写回账号库；
    - ``update_name(name)``：需要时同步账号显示名；
    - ``mark_coin_blocked(day)``：米游币触发人机验证后记录当日熔断日期。
    """

    provider: str
    account: AccountRecord
    target: Target
    update_token: Callable[[str, str], None] | None = None
    update_name: Callable[[str], None] | None = None
    mark_coin_blocked: Callable[[str], None] | None = None
    coin_enabled: bool = True
    kuro_coin_enabled: bool = False
    taygedo_coin_enabled: bool = False


@runtime_checkable
class Provider(Protocol):
    """平台协议 Provider 接口。"""

    name: str
    label: str

    def build_targets(self, account: AccountRecord) -> list[Target]: ...

    async def sign(self, ctx: ProviderContext) -> Outcome: ...


PROVIDERS: dict[str, Provider] = {}


def register_provider(provider: Provider, *, override: bool = False) -> None:
    """注册一个平台 Provider；同名默认不覆盖，避免重复注册。"""

    name = str(getattr(provider, "name", "") or "").strip()
    if not name:
        raise ValueError("Provider.name 不能为空")
    if name in PROVIDERS and not override:
        raise ValueError(f"Provider 已注册：{name}")
    PROVIDERS[name] = provider


def unregister_provider(name: str) -> bool:
    return PROVIDERS.pop(str(name), None) is not None


def clear_providers() -> None:
    PROVIDERS.clear()


def iter_providers() -> list[Provider]:
    return list(PROVIDERS.values())


def get_provider(name: str) -> Provider | None:
    return PROVIDERS.get(str(name))