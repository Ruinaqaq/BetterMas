from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from ..accounts import AccountRecord
from ..state import Outcome, Target

@dataclass(slots=True)
class ProviderContext:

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

    name: str
    label: str

    def build_targets(self, account: AccountRecord) -> list[Target]: ...

    async def sign(self, ctx: ProviderContext) -> Outcome: ...

PROVIDERS: dict[str, Provider] = {}

def register_provider(provider: Provider, *, override: bool = False) -> None:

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
