"""signflow 服务层：把账号库、迁移、Provider 注册表和引擎装配到一起。

插件（``plugin.py``）只与 :class:`SignFlowService` 打交道：配置投影成
:class:`SignFlowSettings` 传进来，数据目录固定在 ``<data>/bettermas/signflow``。
"""

from __future__ import annotations

import logging
import threading
import uuid
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from . import providers as providers_mod
from .accounts import (
    TOKEN_FIELDS,
    AccountRecord,
    AccountsStore,
    SecretCodec,
    default_codec,
)
from .engine import (
    SignFlowEngine,
    SignFlowSettings,
)
from .migrate import MigrationReport, migrate_accounts
from .state import ERR_FATAL, Outcome, SignError, Target
from .providers.base import PROVIDERS, Provider, ProviderContext

logger = logging.getLogger("bettermas.signflow.service")


class SignFlowService:
    """signflow 对外统一入口（同步部分在后台线程调用，异步部分在事件循环调用）。"""

    def __init__(
        self,
        base_dir: str | Path,
        *,
        codec: SecretCodec | None = None,
        settings_provider: Callable[[], SignFlowSettings] | None = None,
        host_config_provider: Callable[[], Any] | None = None,
        signflow_accounts_file: str | Path | None = None,
        legacy_config_dir: str | Path | None = None,
    ) -> None:
        self._base_dir = Path(base_dir)
        self._base_dir.mkdir(parents=True, exist_ok=True)
        self._codec: SecretCodec = codec or default_codec()
        self._accounts = AccountsStore(self._base_dir, self._codec)
        self._settings_provider = settings_provider or SignFlowSettings
        self._host_config_provider = host_config_provider or _default_host_config
        self._signflow_accounts_file = (
            Path(signflow_accounts_file) if signflow_accounts_file else None
        )
        self._legacy_config_dir = (
            Path(legacy_config_dir) if legacy_config_dir else None
        )
        self._engine: SignFlowEngine | None = None
        self._engine_lock = threading.Lock()
        self.last_migration: dict[str, Any] = {}

    # ── 基础组件 ────────────────────────────────────────────────────────────

    @property
    def base_dir(self) -> Path:
        return self._base_dir

    @property
    def accounts(self) -> AccountsStore:
        return self._accounts

    @property
    def engine(self) -> SignFlowEngine:
        with self._engine_lock:
            if self._engine is None:
                self._engine = SignFlowEngine(
                    self._base_dir,
                    targets_provider=self.build_targets,
                    runners={
                        name: self._runner_for(provider)
                        for name, provider in PROVIDERS.items()
                    },
                    settings_provider=self._settings_provider,
                )
            return self._engine

    def register_provider(self, provider: Provider, *, override: bool = False) -> None:
        providers_mod.register_provider(provider, override=override)
        with self._engine_lock:
            if self._engine is not None:
                self._engine.register_runner(
                    provider.name, self._runner_for(provider)
                )

    def register_builtin_providers(self) -> list[str]:
        """注册插件内置的真实平台协议（米游社等）；重复调用保持最新实例。"""

        names: list[str] = []
        for provider in providers_mod.builtin_providers():
            providers_mod.register_provider(provider, override=True)
            with self._engine_lock:
                if self._engine is not None:
                    self._engine.register_runner(
                        provider.name, self._runner_for(provider)
                    )
            names.append(provider.name)
        return names

    def _runner_for(self, provider: Provider) -> Callable[[Target], Any]:
        async def runner(target: Target) -> Outcome:
            account = self._accounts.get(target.account_uid)
            if account is None:
                raise SignError(
                    f"账号不存在：{target.account_name or target.account_uid}",
                    code=ERR_FATAL,
                    retryable=False,
                )

            def update_token(field_name: str, value: str) -> None:
                account.set_token(field_name, value)
                self._accounts.upsert(account)

            def update_name(name: str) -> None:
                clean = str(name or "").strip()[:80]
                if clean and clean != account.name:
                    account.name = clean
                    self._accounts.upsert(account)

            def mark_coin_blocked(day: str) -> None:
                value = str(day or "").strip()[:32]
                if value and account.coin_blocked_on != value:
                    account.coin_blocked_on = value
                    self._accounts.upsert(account)

            try:
                runtime_settings = self._settings_provider()
                coin_enabled = bool(getattr(runtime_settings, "miyoushe_coin", False))
            except Exception:
                coin_enabled = False
            ctx = ProviderContext(
                provider=provider.name,
                account=account,
                target=target,
                update_token=update_token,
                update_name=update_name,
                mark_coin_blocked=mark_coin_blocked,
                coin_enabled=coin_enabled,
            )
            result = provider.sign(ctx)
            if hasattr(result, "__await__"):
                result = await result
            return result

        return runner

    def build_targets(self) -> list[Target]:
        """由「启用的账号 × 已注册 Provider」展开当前可调度的 target。"""

        targets: list[Target] = []
        accounts = self._accounts.enabled()
        for provider in providers_mod.iter_providers():
            name = str(getattr(provider, "name", "") or "")
            if not name:
                continue
            for account in accounts:
                try:
                    items: Iterable[Target] = provider.build_targets(account) or []
                except Exception:  # noqa: BLE001 - 单个 Provider 异常不影响其他平台
                    logger.exception(
                        "bettermas.signflow: %s 展开账号 %s 失败", name, account.uid
                    )
                    continue
                for item in items or []:
                    if not isinstance(item, Target):
                        continue
                    target_id = (item.id or f"{account.uid}:{name}").strip()
                    if not target_id:
                        continue
                    targets.append(
                        Target(
                            id=target_id,
                            name=item.name or account.name or account.uid,
                            provider=item.provider or name,
                            account_uid=item.account_uid or account.uid,
                            account_name=item.account_name or account.name,
                            time=item.time,
                        )
                    )
        return targets

    # ── 迁移 ────────────────────────────────────────────────────────────────

    def auto_migrate(self, *, force: bool = False) -> MigrationReport:
        host_config = None
        try:
            host_config = self._host_config_provider()
        except Exception:  # noqa: BLE001 - 非宿主环境允许没有宿主配置
            logger.debug("bettermas.signflow: 宿主配置不可用，跳过 host-config 来源")
        report = migrate_accounts(
            self._base_dir,
            self._accounts,
            signflow_accounts_file=self._signflow_accounts_file,
            host_config=host_config,
            legacy_config_dir=self._legacy_config_dir,
            force=force,
        )
        self.last_migration = report.to_dict()
        if report.imported or report.source:
            logger.info(
                "bettermas.signflow: 账号迁移完成 source=%s imported=%s total=%s",
                report.source,
                report.imported,
                report.total,
            )
        return report

    def startup_sync(self) -> dict[str, Any]:
        """同步启动步骤（在线程里跑）：自动迁移 + 恢复中断记录。"""

        report = self.auto_migrate()
        recovered = 0
        try:
            recovered = self.engine.recover()
        except Exception:  # noqa: BLE001 - 启动恢复异常不阻塞插件启用
            logger.exception("bettermas.signflow: 启动恢复失败")
        return {**report.to_dict(), "recovered": recovered}

    # ── 账号库维护（设置页） ────────────────────────────────────────────────

    def save_account(self, payload: dict[str, Any]) -> dict[str, Any]:
        """新增或更新账号；新增只填写名称，内部生成 uid；Token 留空保持原值。"""

        uid = str(payload.get("uid") or "").strip()
        name = str(payload.get("name") or "").strip()[:80]
        record: AccountRecord | None = None
        is_new = False
        if not uid:
            if not name:
                raise ValueError("请输入账号名称")
            existing = next(
                (item for item in self._accounts.all() if item.name.strip() == name),
                None,
            )
            if existing is not None:
                raise ValueError("已存在同名账号，请换一个名称")
            uid = uuid.uuid4().hex
            is_new = True
            record = AccountRecord(uid=uid, name=name)
        else:
            if len(uid) > 128:
                raise ValueError("账号标识过长（最多 128 个字符）")
            if ":" in uid or any(ch.isspace() for ch in uid):
                raise ValueError("账号标识不能包含冒号或空白字符")
            record = self._accounts.get(uid)
            is_new = record is None
            if record is None:
                if not name:
                    raise ValueError("账号不存在")
                record = AccountRecord(uid=uid, name=name)
        if record is None:
            raise ValueError("账号不存在")
        uid = record.uid

        if is_new and not name:
            raise ValueError("请输入账号名称")
        if name:
            record.name = name
        if "enabled" in payload:
            record.enabled = bool(payload.get("enabled"))
        elif is_new:
            record.enabled = True

        device_fields = {
            "miyousheDeviceId": "miyoushe_device_id",
            "miyoushe_device_id": "miyoushe_device_id",
            "miyousheDeviceFp": "miyoushe_device_fp",
            "miyoushe_device_fp": "miyoushe_device_fp",
            "coinBlockedOn": "coin_blocked_on",
            "coin_blocked_on": "coin_blocked_on",
        }
        for incoming, attr in device_fields.items():
            if incoming in payload and payload.get(incoming) not in (None, ""):
                current = getattr(record, attr, "")
                if not current:
                    setattr(record, attr, str(payload.get(incoming))[:256])
        if isinstance(payload.get("gameSwitches"), dict):
            switches = {
                str(key).strip(): bool(value)
                for key, value in payload["gameSwitches"].items()
                if str(key).strip()
            }
            if switches:
                record.game_switches.update(switches)
        if payload.get("clearCoinBlocked") is True:
            record.coin_blocked_on = ""

        tokens = payload.get("tokens")
        if isinstance(tokens, dict):
            for field_name in TOKEN_FIELDS:
                if field_name not in tokens:
                    continue
                value = str(tokens.get(field_name) or "").strip()
                if value:
                    record.set_token(field_name, value)

        self._accounts.upsert(record)
        return record.to_public()

    def delete_account(self, uid: str) -> bool:
        return self._accounts.remove(str(uid).strip())

    def account_detail(self, uid: str) -> dict[str, Any]:
        """返回编辑页所需的账号详情（含已解密凭证，仅用于已鉴权的设置页）。"""

        record = self._accounts.get(str(uid).strip())
        if record is None:
            raise KeyError(f"未找到账号：{uid}")
        data = record.to_public()
        data["tokens"] = {
            field_name: str(getattr(record, field_name) or "")
            for field_name in TOKEN_FIELDS
        }
        return data

    # ── 面板 / 接口代理 ─────────────────────────────────────────────────────

    def accounts_public(self) -> list[dict[str, Any]]:
        return self._accounts.public_list()

    async def snapshot(self) -> dict[str, Any]:
        data = await self.engine.snapshot()
        provider_labels: dict[str, str] = {}
        game_options: list[dict[str, str]] = []
        for provider in providers_mod.iter_providers():
            name = str(getattr(provider, "name", "") or "")
            if not name:
                continue
            label = str(getattr(provider, "label", "") or name)
            provider_labels[name] = label
            for item in getattr(provider, "game_options", ()) or ():
                if not isinstance(item, dict):
                    continue
                key = str(item.get("key") or "").strip()
                game_name = str(item.get("name") or "").strip()
                if not key or not game_name:
                    continue
                game_options.append(
                    {
                        "provider": name,
                        "platformLabel": label,
                        "key": key,
                        "name": game_name,
                    }
                )
        for target in data.get("targets") or []:
            if isinstance(target, dict) and not target.get("providerLabel"):
                provider_id = str(target.get("provider") or "")
                target["providerLabel"] = provider_labels.get(provider_id, "")
        data["accounts"] = self.accounts_public()
        data["migration"] = dict(self.last_migration)
        data["providerLabels"] = provider_labels
        data["gameOptions"] = game_options
        return data

    async def run_target(self, target_id: str, *, force: bool = False) -> dict[str, Any]:
        return await self.engine.run_target(target_id, force=force)

    async def run_all(self, *, force: bool = False) -> list[str]:
        return await self.engine.run_all(force=force)

    async def start_target(self, target_id: str, *, force: bool = False) -> dict[str, Any]:
        return await self.engine.start_target(target_id, force=force)

    async def start_all(self, *, force: bool = False) -> list[str]:
        return await self.engine.start_all(force=force)

    async def trigger_all(self) -> list[str]:
        """触发式签到：只启动本周期尚未完成的目标（启动/脚本运行自动签到）。"""

        return await self.engine.trigger_all()

    async def reset_target(self, target_id: str) -> dict[str, Any]:
        return await self.engine.reset_target(target_id)

    async def stop(self) -> None:
        engine = self._engine
        if engine is not None:
            await engine.stop()


def _default_host_config() -> Any:
    """延迟获取宿主 ``Config``；脱离宿主环境时返回 None。"""

    try:
        from auto_mas_core import Config  # type: ignore[import-not-found]

        return Config
    except Exception:  # noqa: BLE001
        return None