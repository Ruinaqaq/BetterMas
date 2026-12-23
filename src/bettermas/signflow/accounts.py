"""signflow 账号库：账号记录、凭据加解密适配与 ``accounts.json`` 存取。

账号字段与 SignFlow 的 ``data/signflow/accounts.json`` 保持一致，迁移时可直接
沿用；Token 在磁盘上由宿主凭据加密（DPAPI / macOS 钥匙串）保护，内存中为明文，
对外公开视图只暴露「是否有值」，不返回任何密文或明文。

模块顶层不导入 ``auto_mas_core``，只在真正构造 :class:`HostSecretCodec` 时
延迟导入宿主工具，便于脱离宿主做单元测试。
"""

from __future__ import annotations

import copy
import json
import logging
import os
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Protocol

logger = logging.getLogger("bettermas.signflow.accounts")

ACCOUNTS_FILE = "accounts.json"
ACCOUNTS_VERSION = 1
DEVICE_FIELDS: tuple[str, ...] = ("miyoushe_device_id", "miyoushe_device_fp")


class CredentialError(RuntimeError):
    """凭据加解密不可用或解密失败；必须失败关闭，不能继续当作明文使用。"""

TOKEN_FIELDS: tuple[str, ...] = (
    "SklandToken",
    "MiyousheToken",
    "CloudGenshinToken",
    "KuroToken",
    "TaygedoToken",
)

_TOKEN_ALIASES: dict[str, str] = {
    **{name.lower(): name for name in TOKEN_FIELDS},
    "skland_token": "SklandToken",
    "miyoushe_token": "MiyousheToken",
    "cloud_genshin_token": "CloudGenshinToken",
    "kuro_token": "KuroToken",
    "taygedo_token": "TaygedoToken",
}

_UID_MAX = 128
_NAME_MAX = 80


def _normalize_last_signed(value: Any) -> str:
    """归一化旧签到时间；过滤旧版本 ``1999/2000`` 占位日期。"""

    if not value:
        return ""
    if hasattr(value, "year"):
        try:
            if int(getattr(value, "year")) <= 2000:
                return ""
            return value.isoformat()[:32]
        except Exception:  # noqa: BLE001 - 非标准时间对象按空处理
            return ""
    text = str(value).strip()
    if text.startswith(("1999-", "2000-", "2000/")):
        return ""
    return text[:32]


class SecretCodec(Protocol):
    """凭据加解密适配：把明文字符串转成可落盘的密文字符串并还原。"""

    def protect(self, value: str) -> str: ...

    def reveal(self, value: str) -> str: ...


class HostSecretCodec:
    """复用宿主的 DPAPI / 钥匙串加密（与 ``encrypted()`` 字段同一套实现）。"""

    def __init__(self) -> None:
        try:
            from auto_mas_core import utils as host_utils

            self._normalize = host_utils.normalize_stored_secret
            self._decrypt = host_utils.decrypt_stored_secret
            self._looks_like = getattr(host_utils, "looks_like_dpapi_blob", None)
        except Exception:
            from app.utils.common.security import (  # type: ignore[import-not-found]
                decrypt_stored_secret,
                looks_like_dpapi_blob,
                normalize_stored_secret,
            )

            self._normalize = normalize_stored_secret
            self._decrypt = decrypt_stored_secret
            self._looks_like = looks_like_dpapi_blob

    def protect(self, value: str) -> str:
        if not value:
            return ""
        return self._normalize(str(value))

    def reveal(self, value: str) -> str:
        if not value:
            return ""
        text = str(value)
        encrypted = is_protected(text) or bool(
            self._looks_like and self._looks_like(text)
        )
        if not encrypted:
            # 旧来源的明文凭据直接返回；macOS 上宿主 decrypt 对无前缀明文会抛错。
            return text
        try:
            result = self._decrypt(text)
        except Exception as error:  # noqa: BLE001 - 失败关闭，绝不把密文当凭据
            raise CredentialError("凭据解密失败，请重新填写该凭据") from error
        if result == text and encrypted:
            raise CredentialError("凭据解密失败，请重新填写该凭据")
        if is_protected(str(result or "")):
            raise CredentialError("凭据解密失败，请重新填写该凭据")
        return str(result or "")


class PlainCodec:
    """显式注入的测试 / 工具脚本编解码器：不做加密，原样存取。

    运行时不再自动回退到该类；宿主加密不可用时 :func:`default_codec` 会抛错。
    """

    def protect(self, value: str) -> str:
        return str(value or "")

    def reveal(self, value: str) -> str:
        return str(value or "")


def default_codec() -> SecretCodec:
    """使用宿主加密；宿主不可用时失败关闭，绝不静默降级为明文落盘。"""

    try:
        return HostSecretCodec()
    except Exception as error:  # noqa: BLE001 - 宿主 SDK 缺失 / 版本不兼容
        raise CredentialError(
            f"宿主凭据加密不可用（{type(error).__name__}: {error}），已拒绝读写签到凭据"
        ) from error


def is_protected(value: str) -> bool:
    """判断一个存储值是否已是密文（DPAPI、macOS 钥匙串或测试用 enc:）。"""

    text = str(value or "")
    return (
        text.startswith("DPAPI:")
        or text.startswith("MACOS-KEYCHAIN-V1:")
        or text.startswith("enc:")
    )


@dataclass(slots=True)
class AccountRecord:
    uid: str
    name: str = ""
    enabled: bool = True
    last_signed_on: str = ""
    miyoushe_device_id: str = ""
    miyoushe_device_fp: str = ""
    coin_blocked_on: str = ""
    game_switches: dict[str, bool] = field(default_factory=dict)
    SklandToken: str = ""
    MiyousheToken: str = ""
    CloudGenshinToken: str = ""
    KuroToken: str = ""
    TaygedoToken: str = ""
    # 解密失败的字段名（仅内存态，不落盘）：值为空，UI 据此提示重新填写。
    credential_errors: set[str] = field(default_factory=set)
    # 解密失败字段的原始密文（仅内存态）：未重新填写前原样写回，避免保存其他字段时擦除可恢复密文。
    _stored_raw: dict[str, str] = field(default_factory=dict, repr=False)

    # ── 凭据访问 ──

    def token(self, field_name: str) -> str:
        """读取某个 Token 明文；字段名非法时抛 ValueError。"""

        canonical = normalize_token_field(field_name)
        if canonical is None:
            raise ValueError(f"未知的凭据字段：{field_name}")
        return str(getattr(self, canonical) or "")

    def set_token(self, field_name: str, value: str) -> None:
        canonical = normalize_token_field(field_name)
        if canonical is None:
            raise ValueError(f"未知的凭据字段：{field_name}")
        clean = str(value or "")
        setattr(self, canonical, clean)
        if clean:
            self.credential_errors.discard(canonical)
            self._stored_raw.pop(canonical, None)

    def token_available(self) -> dict[str, bool]:
        return {name: bool(getattr(self, name)) for name in TOKEN_FIELDS}

    # ── 开关 ──

    def switch(self, key: str, default: bool = True) -> bool:
        """查询某个游戏开关；未配置的开关按开启处理。"""

        return bool(self.game_switches.get(str(key), default))

    # ── 序列化 ──

    def to_storage(self, codec: SecretCodec) -> dict[str, Any]:
        """落盘格式：Token 与米游社设备字段均经 codec 加密。

        解密失败且用户尚未重新填写的字段，写回原始密文而不是空串，
        避免切换开关 / 改名 / 其他平台刷新 Token 时永久擦除可恢复密文。
        """

        def _serialize(name: str, value: str) -> str:
            text = str(value or "")
            if text:
                return codec.protect(text)
            raw = self._stored_raw.get(name, "")
            if raw:
                return raw
            return ""

        data: dict[str, Any] = {
            "uid": self.uid,
            "name": self.name,
            "enabled": bool(self.enabled),
            "last_signed_on": self.last_signed_on,
            "miyoushe_device_id": _serialize(
                "miyoushe_device_id", self.miyoushe_device_id
            ),
            "miyoushe_device_fp": _serialize(
                "miyoushe_device_fp", self.miyoushe_device_fp
            ),
            "coin_blocked_on": self.coin_blocked_on,
            "game_switches": {
                str(key): bool(value) for key, value in self.game_switches.items()
            },
        }
        for name in TOKEN_FIELDS:
            data[name] = _serialize(name, str(getattr(self, name) or ""))
        return data

    @classmethod
    def from_storage(cls, raw: Any, codec: SecretCodec) -> "AccountRecord | None":
        """从落盘结构还原；缺 uid 的记录直接丢弃。"""

        if not isinstance(raw, dict):
            return None
        uid = str(raw.get("uid") or "").strip()[:_UID_MAX]
        if not uid:
            return None
        switches_raw = raw.get("game_switches")
        switches: dict[str, bool] = {}
        if isinstance(switches_raw, dict):
            for key, value in switches_raw.items():
                key_text = str(key).strip()
                if key_text:
                    switches[key_text] = bool(value)
        record = cls(
            uid=uid,
            name=str(raw.get("name") or "").strip()[:_NAME_MAX],
            enabled=bool(raw.get("enabled", True)),
            last_signed_on=str(raw.get("last_signed_on") or "")[:32],
            coin_blocked_on=str(raw.get("coin_blocked_on") or "")[:32],
            game_switches=switches,
        )
        for name, limit in (("miyoushe_device_id", 128), ("miyoushe_device_fp", 256)):
            stored = str(raw.get(name) or "")
            setattr(
                record,
                name,
                _reveal_stored(codec, stored, record, name)[:limit],
            )
        for name in TOKEN_FIELDS:
            raw_value = raw.get(name)
            if raw_value in (None, ""):
                alias_value = raw.get(name.lower()) or raw.get(_snake(name))
                raw_value = alias_value
            stored = str(raw_value or "")
            setattr(record, name, _reveal_stored(codec, stored, record, name))
        return record

    def to_public(self) -> dict[str, Any]:
        """对外视图：绝不包含 Token 明文或密文，只给是否已配置。"""

        return {
            "uid": self.uid,
            "name": self.name,
            "enabled": bool(self.enabled),
            "lastSignedOn": self.last_signed_on,
            "coinBlockedOn": self.coin_blocked_on,
            "hasDeviceId": bool(self.miyoushe_device_id),
            "hasDeviceFp": bool(self.miyoushe_device_fp),
            "gameSwitches": {
                str(key): bool(value) for key, value in self.game_switches.items()
            },
            "tokens": self.token_available(),
            "credentialErrors": sorted(self.credential_errors),
        }


def _reveal_stored(
    codec: SecretCodec,
    stored: str,
    record: AccountRecord,
    field_name: str,
) -> str:
    """解密单个落盘字段；失败时返回空串并标记，绝不返回密文。"""

    if not stored:
        return ""
    try:
        value = codec.reveal(stored)
    except Exception:  # noqa: BLE001 - 单条凭据异常不影响其他字段
        record.credential_errors.add(field_name)
        record._stored_raw[field_name] = stored
        logger.warning("bettermas.signflow: 账号 %s 的 %s 解密失败", record.uid, field_name)
        return ""
    if is_protected(stored) and value == stored:
        record.credential_errors.add(field_name)
        record._stored_raw[field_name] = stored
        logger.warning(
            "bettermas.signflow: 账号 %s 的 %s 解密失败（密文无法还原）",
            record.uid,
            field_name,
        )
        return ""
    if value:
        record.credential_errors.discard(field_name)
        record._stored_raw.pop(field_name, None)
    return str(value or "")


def _snake(name: str) -> str:
    out: list[str] = []
    for index, char in enumerate(name):
        if char.isupper() and index > 0:
            out.append("_")
        out.append(char.lower())
    return "".join(out)


def normalize_token_field(name: str) -> str | None:
    """把 Token 字段名（含常见别名 / 大小写）规整成规范名。"""

    text = str(name or "").strip()
    if text in TOKEN_FIELDS:
        return text
    return _TOKEN_ALIASES.get(text.lower())


def record_from_mapping(raw: Any) -> AccountRecord | None:
    """从外部来源（宿主配置 / YAML 快照）映射构造记录；Token 视为明文。"""

    if not isinstance(raw, dict):
        return None
    uid = str(raw.get("uid") or raw.get("Uid") or "").strip()[:_UID_MAX]
    if not uid:
        return None
    switches_raw = raw.get("game_switches")
    if switches_raw is None:
        switches_raw = raw.get("GameSwitches")
    switches: dict[str, bool] = {}
    if isinstance(switches_raw, dict):
        for key, value in switches_raw.items():
            key_text = str(key).strip()
            if key_text:
                switches[key_text] = bool(value)
    elif isinstance(switches_raw, str) and switches_raw.strip():
        try:
            parsed = json.loads(switches_raw)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            for key, value in parsed.items():
                key_text = str(key).strip()
                if key_text:
                    switches[key_text] = bool(value)

    last_signed = (
        raw.get("last_signed_on")
        or raw.get("LastSignDate")
        or raw.get("last_sign_date")
        or ""
    )
    record = AccountRecord(
        uid=uid,
        name=str(raw.get("name") or raw.get("Name") or "").strip()[:_NAME_MAX],
        enabled=bool(_first(raw, ("enabled", "Enabled"), True)),
        last_signed_on=_normalize_last_signed(last_signed),
        miyoushe_device_id=str(
            _first(
                raw,
                ("miyoushe_device_id", "MiyousheDeviceId", "miyousheDeviceId"),
                "",
            )
            or ""
        ),
        miyoushe_device_fp=str(
            _first(
                raw,
                ("miyoushe_device_fp", "MiyousheDeviceFp", "Fp", "miyousheDeviceFp"),
                "",
            )
            or ""
        ),
        coin_blocked_on=str(
            _first(raw, ("coin_blocked_on", "coinBlockedOn"), "") or ""
        )[:32],
        game_switches=switches,
    )
    for name in TOKEN_FIELDS:
        value = _first(raw, (name, name.lower(), _snake(name)), "")
        setattr(record, name, str(value or ""))
    return record


def _first(raw: dict[str, Any], keys: tuple[str, ...], default: Any) -> Any:
    for key in keys:
        if key in raw and raw[key] not in (None, ""):
            return raw[key]
    return default


class AccountsStore:
    """``accounts.json`` 的读写与增删改；线程安全（路由 / 后台任务共享）。"""

    def __init__(
        self,
        data_dir: str | os.PathLike[str],
        codec: SecretCodec | None = None,
    ) -> None:
        self._data_dir = Path(data_dir)
        self._codec: SecretCodec = codec or default_codec()
        self._lock = threading.RLock()
        self._accounts: dict[str, AccountRecord] = {}
        self.load()

    @property
    def file_path(self) -> Path:
        return self._data_dir / ACCOUNTS_FILE

    @property
    def codec(self) -> SecretCodec:
        return self._codec

    # ── 读写 ──

    def load(self) -> None:
        with self._lock:
            self._accounts = {}
            try:
                raw = json.loads(self.file_path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                return
            except (OSError, ValueError) as error:
                logger.warning(
                    "bettermas.signflow: 账号库无法读取（%s）：%s",
                    self.file_path,
                    error,
                )
                self._backup_corrupt()
                return
            items = raw.get("accounts") if isinstance(raw, dict) else raw
            if not isinstance(items, list):
                logger.warning(
                    "bettermas.signflow: 账号库结构异常（%s），已备份并重建",
                    self.file_path,
                )
                self._backup_corrupt()
                return
            for item in items:
                record = AccountRecord.from_storage(item, self._codec)
                if record is not None:
                    self._accounts[record.uid] = record

    def _backup_corrupt(self) -> None:
        """损坏的 accounts.json 先改名备份为 ``.corrupt``，避免下次保存直接覆盖。"""

        if not self.file_path.exists():
            return
        backup = self.file_path.with_name(self.file_path.name + ".corrupt")
        if backup.exists():
            backup = self.file_path.with_name(
                f"{self.file_path.name}.corrupt.{int(time.time())}"
            )
        try:
            os.replace(self.file_path, backup)
            logger.warning(
                "bettermas.signflow: 已将损坏的账号库备份到 %s", backup
            )
        except OSError:
            logger.exception("bettermas.signflow: 备份损坏的账号库失败")

    def save(self) -> None:
        with self._lock:
            self._data_dir.mkdir(parents=True, exist_ok=True)
            payload = {
                "version": ACCOUNTS_VERSION,
                "accounts": [
                    record.to_storage(self._codec)
                    for record in self._accounts.values()
                ],
            }
            text = json.dumps(payload, ensure_ascii=False, indent=2)
            fd, temp_name = tempfile.mkstemp(
                prefix=".signflow_accounts.", suffix=".tmp", dir=str(self._data_dir)
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                    handle.write(text)
                os.replace(temp_name, self.file_path)
            except BaseException:
                try:
                    os.unlink(temp_name)
                except OSError:
                    pass
                raise

    # ── 查询 ──

    def all(self) -> list[AccountRecord]:
        with self._lock:
            return list(self._accounts.values())

    def enabled(self) -> list[AccountRecord]:
        with self._lock:
            return [record for record in self._accounts.values() if record.enabled]

    def get(self, uid: str) -> AccountRecord | None:
        with self._lock:
            return self._accounts.get(str(uid))

    def count(self) -> int:
        with self._lock:
            return len(self._accounts)

    def public_list(self) -> list[dict[str, Any]]:
        with self._lock:
            return [record.to_public() for record in self._accounts.values()]

    # ── 修改 ──

    def upsert(self, record: AccountRecord, *, persist: bool = True) -> AccountRecord:
        with self._lock:
            if not record.uid:
                raise ValueError("账号 uid 不能为空")
            self._accounts[record.uid] = record
            if persist:
                self.save()
            return record

    def update_account(
        self,
        uid: str,
        mutator: Callable[[AccountRecord, bool], None],
        *,
        create: AccountRecord | None = None,
        persist: bool = True,
    ) -> AccountRecord | None:
        """在账号库锁内原子完成「读取当前记录 → 副本修改 → 写回」。

        ``mutator(record, is_new)`` 持有账号库锁执行；修改位于深拷贝上，抛异常
        或校验失败时原账号不变、不落盘。这样不会用锁外取得的旧副本覆盖后台刚
        刷新写入的 Token。
        """

        key = str(uid)
        with self._lock:
            current = self._accounts.get(key)
            if current is None:
                if create is None:
                    return None
                record = create
                is_new = True
            else:
                record = copy.deepcopy(current)
                is_new = False
            mutator(record, is_new)
            self._accounts[key] = record
            if persist:
                self.save()
            return record

    def remove(self, uid: str, *, persist: bool = True) -> bool:
        with self._lock:
            removed = self._accounts.pop(str(uid), None) is not None
            if removed and persist:
                self.save()
            return removed

    def set_enabled(self, uid: str, enabled: bool) -> AccountRecord | None:
        with self._lock:
            record = self._accounts.get(str(uid))
            if record is None:
                return None
            record.enabled = bool(enabled)
            self.save()
            return record

    def set_token(self, uid: str, field_name: str, value: str) -> AccountRecord | None:
        with self._lock:
            record = self._accounts.get(str(uid))
            if record is None:
                return None
            record.set_token(field_name, value)
            self.save()
            return record

    # 后台签到回调专用：只更新仍存在的账号，账号被删除后绝不重新插入。

    def update_token_if_exists(self, uid: str, field_name: str, value: str) -> bool:
        with self._lock:
            record = self._accounts.get(str(uid))
            if record is None:
                return False
            record.set_token(field_name, value)
            record.credential_errors.discard(normalize_token_field(field_name) or field_name)
            self.save()
            return True

    def update_token_if_unchanged(
        self, uid: str, field_name: str, expected: str, value: str
    ) -> str:
        """仅当凭据仍等于 ``expected`` 时写回轮换后的值。

        返回 ``missing`` / ``conflict`` / ``unchanged`` / ``saved``；比较与落盘都在
        账号库锁内完成，避免森空岛养成查询刷新 Token 时覆盖用户刚改过的凭据。
        """

        canonical = normalize_token_field(field_name)
        if canonical is None:
            raise ValueError(f"未知的凭据字段：{field_name}")
        with self._lock:
            record = self._accounts.get(str(uid))
            if record is None:
                return "missing"
            current = record.token(canonical)
            if current != str(expected or ""):
                return "conflict"
            clean = str(value or "")
            if current == clean:
                return "unchanged"
            record.set_token(canonical, clean)
            self.save()
            return "saved"

    def update_name_if_exists(self, uid: str, name: str) -> bool:
        clean = str(name or "").strip()[:_NAME_MAX]
        if not clean:
            return False
        with self._lock:
            record = self._accounts.get(str(uid))
            if record is None or record.name == clean:
                return False
            record.name = clean
            self.save()
            return True

    def mark_coin_blocked_if_exists(self, uid: str, day: str) -> bool:
        value = str(day or "").strip()[:32]
        if not value:
            return False
        with self._lock:
            record = self._accounts.get(str(uid))
            if record is None or record.coin_blocked_on == value:
                return False
            record.coin_blocked_on = value
            self.save()
            return True

    def merge_records(
        self,
        records: list[AccountRecord],
        *,
        replace_tokens: bool = False,
        persist: bool = True,
        preserve_existing: bool = False,
    ) -> int:
        """把外部来源的账号合并进来（按 uid 去重）；返回新增或更新的条数。

        ``preserve_existing=True`` 用于旧版本社区功能关闭后的自动接管：只补齐账号库
        缺失的账号、Token 与缓存字段，不覆盖用户已修改的名称 / 启用状态。
        """

        changed = 0
        with self._lock:
            for incoming in records:
                if not incoming.uid:
                    continue
                current = self._accounts.get(incoming.uid)
                if current is None:
                    self._accounts[incoming.uid] = incoming
                    changed += 1
                    continue
                merged = False
                if not preserve_existing:
                    if incoming.name and incoming.name != current.name:
                        current.name = incoming.name
                        merged = True
                    if incoming.enabled != current.enabled:
                        current.enabled = incoming.enabled
                        merged = True
                if incoming.last_signed_on and not current.last_signed_on:
                    current.last_signed_on = incoming.last_signed_on
                    merged = True
                elif current.last_signed_on and str(current.last_signed_on).startswith(
                    ("1999-", "2000-", "2000/")
                ):
                    # 清理旧版本迁移留下的占位日期
                    current.last_signed_on = ""
                    merged = True
                for attr in ("miyoushe_device_id", "miyoushe_device_fp", "coin_blocked_on"):
                    value = getattr(incoming, attr)
                    if value and not getattr(current, attr):
                        setattr(current, attr, value)
                        current.credential_errors.discard(attr)
                        current._stored_raw.pop(attr, None)
                        merged = True
                for key, value in incoming.game_switches.items():
                    if key not in current.game_switches:
                        current.game_switches[key] = value
                        merged = True
                for name in TOKEN_FIELDS:
                    value = getattr(incoming, name)
                    if value and (replace_tokens or not getattr(current, name)):
                        current.set_token(name, value)
                        merged = True
                # 来源中解密失败的字段：当前账号同字段为空时保留其原密文与错误标记，
                # 避免合并后无法恢复来源里的密文。
                failed_fields = set(incoming._stored_raw) | set(
                    incoming.credential_errors
                )
                for name in failed_fields:
                    if getattr(current, name, ""):
                        continue
                    raw = incoming._stored_raw.get(name, "")
                    if raw and name not in current._stored_raw:
                        current._stored_raw[name] = raw
                        current.credential_errors.add(name)
                        merged = True
                    elif (
                        not raw
                        and name in incoming.credential_errors
                        and name not in current._stored_raw
                    ):
                        current.credential_errors.add(name)
                        merged = True
                if merged:
                    changed += 1
            if changed and persist:
                self.save()
        return changed