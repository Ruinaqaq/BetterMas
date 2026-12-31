from __future__ import annotations

import asyncio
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
    normalize_token_field,
)
from .credentials import PendingTokenStore
from .engine import (
    SignFlowEngine,
    SignFlowSettings,
)
from .migrate import MigrationReport, migrate_accounts
from .state import ERR_FATAL, Outcome, SignError, Target
from .providers.base import PROVIDERS, Provider, ProviderContext

logger = logging.getLogger("bettermas.signflow.service")

DEFAULT_PROVIDER_TOKEN_FIELD: dict[str, str] = {
    "miyoushe": "MiyousheToken",
    "skland": "SklandToken",
    "kuro": "KuroToken",
    "taygedo": "TaygedoToken",
}

class SignFlowService:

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
        self._pending_tokens = PendingTokenStore()
        self.last_migration: dict[str, Any] = {}

    @property
    def base_dir(self) -> Path:
        return self._base_dir

    @property
    def accounts(self) -> AccountsStore:
        return self._accounts

    @property
    def pending_tokens(self) -> PendingTokenStore:
        return self._pending_tokens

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
                self._accounts.update_token_if_exists(account.uid, field_name, value)

            def update_name(name: str) -> None:
                self._accounts.update_name_if_exists(account.uid, name)

            def mark_coin_blocked(day: str) -> None:
                self._accounts.mark_coin_blocked_if_exists(account.uid, day)

            try:
                runtime_settings = self._settings_provider()
                coin_enabled = bool(getattr(runtime_settings, "miyoushe_coin", False))
                kuro_coin_enabled = bool(getattr(runtime_settings, "kuro_coin", False))
                taygedo_coin_enabled = bool(getattr(runtime_settings, "taygedo_coin", False))
            except Exception:
                coin_enabled = False
                kuro_coin_enabled = False
                taygedo_coin_enabled = False
            ctx = ProviderContext(
                provider=provider.name,
                account=account,
                target=target,
                update_token=update_token,
                update_name=update_name,
                mark_coin_blocked=mark_coin_blocked,
                coin_enabled=coin_enabled,
                kuro_coin_enabled=kuro_coin_enabled,
                taygedo_coin_enabled=taygedo_coin_enabled,
            )
            result = provider.sign(ctx)
            if hasattr(result, "__await__"):
                result = await result
            return result

        return runner

    def build_targets(self) -> list[Target]:

        targets: list[Target] = []
        accounts = self._accounts.enabled()
        for provider in providers_mod.iter_providers():
            name = str(getattr(provider, "name", "") or "")
            if not name:
                continue
            for account in accounts:
                try:
                    items: Iterable[Target] = provider.build_targets(account) or []
                except Exception:  # noqa: BLE001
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

    def auto_migrate(self, *, force: bool = False) -> MigrationReport:
        host_config = None
        try:
            host_config = self._host_config_provider()
        except Exception:  # noqa: BLE001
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

        report = self.auto_migrate()
        recovered = 0
        try:
            recovered = self.engine.recover()
        except Exception:  # noqa: BLE001
            logger.exception("bettermas.signflow: 启动恢复失败")
        return {**report.to_dict(), "recovered": recovered}

    def write_login_token(
        self, uid: str, field_name: str, token: str
    ) -> dict[str, Any] | None:

        canonical = normalize_token_field(field_name)
        if canonical is None:
            raise ValueError(f"未知的凭据字段：{field_name}")
        clean_uid = str(uid or "").strip()
        if not clean_uid:
            return None
        if not self._accounts.update_token_if_exists(clean_uid, canonical, str(token or "")):
            return None
        record = self._accounts.get(clean_uid)
        return record.to_public() if record is not None else None

    def stash_login_token(self, field_name: str, token: str) -> str:

        canonical = normalize_token_field(field_name)
        if canonical is None:
            raise ValueError(f"未知的凭据字段：{field_name}")
        return self._pending_tokens.put(canonical, str(token or ""))

    async def apply_login_token(
        self, uid: str, field_name: str, token: str
    ) -> dict[str, Any] | None:

        account = await asyncio.to_thread(
            self.write_login_token, uid, field_name, token
        )
        if account is None:
            return None
        try:
            await self.reset_login_blocked_targets(uid, token_fields=[field_name])
            self.engine.wake()
        except Exception:  # noqa: BLE001
            logger.exception(
                "bettermas.signflow: 账号 %s 更新 %s 后重置登录失效目标失败",
                uid,
                field_name,
            )
        return account

    def providers_for_token_fields(self, token_fields: Iterable[str]) -> set[str]:

        requested = {
            canonical
            for canonical in (normalize_token_field(item) for item in token_fields)
            if canonical is not None
        }
        if not requested:
            return set()
        matched: set[str] = set()
        for provider in providers_mod.iter_providers():
            provider_name = str(getattr(provider, "name", "") or "").strip()
            if not provider_name:
                continue
            declared = getattr(provider, "TOKEN_FIELDS", None)
            if declared:
                declared_fields = {
                    canonical
                    for canonical in (
                        normalize_token_field(item) for item in declared
                    )
                    if canonical is not None
                }
                if requested & declared_fields:
                    matched.add(provider_name)
                continue
            default_field = DEFAULT_PROVIDER_TOKEN_FIELD.get(provider_name)
            if default_field in requested:
                matched.add(provider_name)
        return matched

    def save_account(self, payload: dict[str, Any]) -> dict[str, Any]:

        account, _changed = self.save_account_ex(payload)
        return account

    def save_account_ex(
        self, payload: dict[str, Any]
    ) -> tuple[dict[str, Any], set[str]]:

        changed_tokens: set[str] = set()
        uid = str(payload.get("uid") or "").strip()
        name = str(payload.get("name") or "").strip()[:80]
        create_record: AccountRecord | None = None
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
            create_record = AccountRecord(uid=uid, name=name)
        else:
            if len(uid) > 128:
                raise ValueError("账号标识过长（最多 128 个字符）")
            if ":" in uid or any(ch.isspace() for ch in uid):
                raise ValueError("账号标识不能包含冒号或空白字符")
            if self._accounts.get(uid) is None:
                if not name:
                    raise ValueError("账号不存在")
                create_record = AccountRecord(uid=uid, name=name)

        device_fields = {
            "miyousheDeviceId": "miyoushe_device_id",
            "miyoushe_device_id": "miyoushe_device_id",
            "miyousheDeviceFp": "miyoushe_device_fp",
            "miyoushe_device_fp": "miyoushe_device_fp",
            "coinBlockedOn": "coin_blocked_on",
            "coin_blocked_on": "coin_blocked_on",
        }

        def mutate(record: AccountRecord, is_new: bool) -> None:
            if name:
                record.name = name
            if "enabled" in payload:
                record.enabled = bool(payload.get("enabled"))
            elif is_new:
                record.enabled = True
            for incoming, attr in device_fields.items():
                if incoming in payload and payload.get(incoming) not in (None, ""):
                    current_value = getattr(record, attr, "")
                    if not current_value:
                        setattr(record, attr, str(payload.get(incoming))[:256])
                        record.credential_errors.discard(attr)
                        record._stored_raw.pop(attr, None)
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
                        changed_tokens.add(field_name)
            pending_requests: dict[str, str] = {}
            pending = payload.get("pendingTokens")
            if isinstance(pending, dict):
                for field_name in TOKEN_FIELDS:
                    if field_name in changed_tokens:
                        continue
                    credential_id = str(pending.get(field_name) or "").strip()
                    if credential_id:
                        pending_requests[field_name] = credential_id
            if pending_requests:
                resolved_tokens = self._pending_tokens.pop_fields(pending_requests)
                for field_name, token_value in resolved_tokens.items():
                    record.set_token(field_name, token_value)
                    changed_tokens.add(field_name)

        saved = self._accounts.update_account(uid, mutate, create=create_record)
        if saved is None:
            raise ValueError("账号不存在")
        return saved.to_public(), changed_tokens

    def delete_account(self, uid: str) -> bool:
        return self._accounts.remove(str(uid).strip())

    async def delete_account_and_cancel(self, uid: str) -> bool:

        clean = str(uid).strip()
        await self.engine.cancel_account_targets(clean)
        return await asyncio.to_thread(self.delete_account, clean)

    async def reset_login_blocked_targets(
        self, uid: str, *, token_fields: Iterable[str] | None = None
    ) -> list[str]:

        provider_names: set[str] | None = None
        if token_fields is not None:
            provider_names = self.providers_for_token_fields(token_fields)
            if not provider_names:
                return []
        return await self.engine.reset_account_targets(
            str(uid).strip(), providers=provider_names
        )

    def account_detail(self, uid: str) -> dict[str, Any]:

        record = self._accounts.get(str(uid).strip())
        if record is None:
            raise KeyError(f"未找到账号：{uid}")
        return record.to_public()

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

        return await self.engine.trigger_all()

    async def trigger_cleanup(self) -> list[str]:

        return await self.engine.trigger_cleanup()

    async def reset_target(self, target_id: str) -> dict[str, Any]:
        return await self.engine.reset_target(target_id)

    async def stop(self) -> None:
        engine = self._engine
        if engine is not None:
            await engine.stop()

def _default_host_config() -> Any:

    try:
        from auto_mas_core import Config  # type: ignore[import-not-found]

        return Config
    except Exception:  # noqa: BLE001
        return None
