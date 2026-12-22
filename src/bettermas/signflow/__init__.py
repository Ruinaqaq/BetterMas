"""BetterMas 内置 signflow（游戏社区签到流程管理）模块。

分层：
- ``state``：状态 / 结果 / 错误码常量、周期换算、退避；
- ``store``：账本 ``state.json`` 的原子存取与换日滚动；
- ``engine``：调度、状态机、重试、恢复、并发与面板状态投影；
- ``accounts``：账号库 ``accounts.json`` 与宿主凭据加密适配；
- ``providers``：平台协议 Provider 接口与注册表（P1 为空实现）；
- ``migrate``：从旧 SignFlow / 宿主旧配置迁移账号；
- ``service``：装配层，插件只与它交互。

模块顶层只依赖标准库与同包模块，宿主 SDK 一律延迟导入。
"""

from __future__ import annotations

from .accounts import (
    TOKEN_FIELDS,
    AccountRecord,
    AccountsStore,
    HostSecretCodec,
    PlainCodec,
    SecretCodec,
    default_codec,
)
from .engine import (
    SignFlowBusyError,
    SignFlowEngine,
    SignFlowSettings,
)
from .providers import (
    Provider,
    ProviderContext,
    get_provider,
    iter_providers,
    register_provider,
)
from .service import SignFlowService
from .state import (
    ERR_AUTH,
    ERR_CAPTCHA,
    ERR_FATAL,
    ERR_INTERRUPTED,
    ERR_NETWORK,
    ERR_NO_PROVIDER,
    ERR_PLATFORM,
    RESULT_ALREADY,
    RESULT_FAILED,
    RESULT_RISK,
    RESULT_SKIPPED,
    RESULT_SUCCESS,
    STATE_BLOCKED,
    STATE_DONE,
    STATE_FAILED,
    STATE_PENDING,
    STATE_RUNNING,
    STATE_WAITING,
    GameResult,
    Outcome,
    SignError,
    Target,
)

__all__ = [
    "ERR_AUTH",
    "ERR_CAPTCHA",
    "ERR_FATAL",
    "ERR_INTERRUPTED",
    "ERR_NETWORK",
    "ERR_NO_PROVIDER",
    "ERR_PLATFORM",
    "RESULT_ALREADY",
    "RESULT_FAILED",
    "RESULT_RISK",
    "RESULT_SKIPPED",
    "RESULT_SUCCESS",
    "STATE_BLOCKED",
    "STATE_DONE",
    "STATE_FAILED",
    "STATE_PENDING",
    "STATE_RUNNING",
    "STATE_WAITING",
    "TOKEN_FIELDS",
    "AccountRecord",
    "AccountsStore",
    "GameResult",
    "HostSecretCodec",
    "Outcome",
    "PlainCodec",
    "Provider",
    "ProviderContext",
    "SecretCodec",
    "SignError",
    "SignFlowBusyError",
    "SignFlowEngine",
    "SignFlowService",
    "SignFlowSettings",
    "Target",
    "default_codec",
    "get_provider",
    "iter_providers",
    "register_provider",
]