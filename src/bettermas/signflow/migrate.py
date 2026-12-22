"""从既有签到实现迁移并持续接管账号到 BetterMas signflow 账号库。

来源（全部扫描并合并，同一 uid 以优先级靠前的来源为准）：

1. ``signflow``：独立 SignFlow 插件的 ``data/signflow/accounts.json``；
2. ``host-config``：AUTO-MAS 宿主的 ``Config.ToolsConfig.GameSign_Accounts``；
3. ``legacy-yaml``：宿主旧配置快照 ``config/game_sign_accounts.yaml``；
4. ``legacy-json``：更早的宿主快照 ``config/GameSignAccounts.json``。

AUTO-MAS 5.9 / 5.10b1 的旧社区签到功能会在后续版本关闭，因此插件首次启用时
自动扫描这些旧来源并接管其中的账号与缓存，完成后写入迁移标记；之后启动不再
重复扫描旧来源。需要重新检查旧来源时，可使用手动迁移接口（``force=True`` 时
覆盖式合并）。已接管过的账号若被用户删除，会通过 ``known_uids`` 防止被重新导入。
"""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from .accounts import (
    TOKEN_FIELDS,
    AccountRecord,
    AccountsStore,
    SecretCodec,
    is_protected,
    record_from_mapping,
)
from .state import iso, now_utc8

logger = logging.getLogger("bettermas.signflow.migrate")

MARKER_FILE = "accounts.migrated"
MARKER_SCHEMA = 3


@dataclass(slots=True)
class MigrationReport:
    source: str = ""
    imported: int = 0
    total: int = 0
    marker_written: bool = False
    already_done: bool = False
    forced: bool = False
    tried: list[dict[str, Any]] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)
    cache: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def marker_path(base_dir: str | Path) -> Path:
    return Path(base_dir) / MARKER_FILE


def read_marker(base_dir: str | Path) -> dict[str, Any] | None:
    path = marker_path(base_dir)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return raw if isinstance(raw, dict) else None


def write_marker(base_dir: str | Path, payload: dict[str, Any]) -> None:
    path = marker_path(base_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def _reveal_tokens(record: AccountRecord, codec: SecretCodec) -> AccountRecord:
    """把来源里的 Token 与米游社设备字段（可能是密文或明文）还原成明文。

    先解密再按明文长度截断设备字段，避免把 DPAPI 密文截断后当明文落盘；
    解密失败时清空该字段并记录错误，绝不把密文当凭据继续使用。
    """

    for name in TOKEN_FIELDS + ("miyoushe_device_id", "miyoushe_device_fp"):
        value = str(getattr(record, name) or "")
        if not value:
            continue
        try:
            setattr(record, name, codec.reveal(value))
        except Exception:  # noqa: BLE001 - 单条解密失败清空字段，等待用户重填
            logger.warning("bettermas.signflow: 迁移账号 %s 的 %s 解密失败", record.uid, name)
            record.credential_errors.add(name)
            record._stored_raw[name] = value
            setattr(record, name, "")
            continue
        if is_protected(value) and getattr(record, name) == value:
            logger.warning(
                "bettermas.signflow: 迁移账号 %s 的 %s 解密失败（密文无法还原）",
                record.uid,
                name,
            )
            record.credential_errors.add(name)
            record._stored_raw[name] = value
            setattr(record, name, "")
            continue
        record.credential_errors.discard(name)
        record._stored_raw.pop(name, None)
    record.miyoushe_device_id = record.miyoushe_device_id[:128]
    record.miyoushe_device_fp = record.miyoushe_device_fp[:256]
    return record


# ── 来源一：SignFlow accounts.json ──────────────────────────────────────────


def load_from_signflow(
    path: str | Path, codec: SecretCodec
) -> list[AccountRecord]:
    file_path = Path(path)
    try:
        raw = json.loads(file_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        if file_path.exists():
            logger.warning("bettermas.signflow: 读取 %s 失败：%s", file_path, error)
        return []
    items = raw.get("accounts") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        return []
    records: list[AccountRecord] = []
    for item in items:
        record = record_from_mapping(item)
        if record is not None:
            records.append(_reveal_tokens(record, codec))
    return records


# ── 来源二：宿主 Config.ToolsConfig.GameSign_Accounts ───────────────────────


def _entry_to_mapping(entry: Any) -> dict[str, Any] | None:
    group = getattr(entry, "GameSignAccount", entry)
    if hasattr(group, "model_dump"):
        try:
            data = group.model_dump()
        except Exception:  # noqa: BLE001 - 宿主模型导出失败则跳过该账号
            return None
        return data if isinstance(data, dict) else None
    if isinstance(group, dict):
        return group
    return None


def load_from_host_config(host_config: Any, codec: SecretCodec) -> list[AccountRecord]:
    if host_config is None:
        return []
    try:
        tools = getattr(host_config, "ToolsConfig", None)
        collection = getattr(tools, "GameSign_Accounts", None) if tools is not None else None
    except Exception:  # noqa: BLE001 - 宿主配置结构异常不影响其他来源
        logger.exception("bettermas.signflow: 读取宿主签到账号配置失败")
        return []
    if collection is None:
        return []

    pairs: list[tuple[Any, Any]] = []
    try:
        if hasattr(collection, "items"):
            pairs = list(collection.items())
        elif hasattr(collection, "values"):
            pairs = [(None, value) for value in collection.values()]
        elif isinstance(collection, (list, tuple)):
            pairs = [(None, value) for value in collection]
    except Exception:  # noqa: BLE001
        logger.exception("bettermas.signflow: 遍历宿主签到账号配置失败")
        return []

    records: list[AccountRecord] = []
    for key, entry in pairs:
        raw = _entry_to_mapping(entry)
        if not raw:
            continue
        uid = str(key).strip() if key is not None else ""
        if not uid:
            uid = str(raw.get("uid") or getattr(entry, "uid", "") or "").strip()
        if not uid:
            continue
        mapping = dict(raw)
        mapping["uid"] = uid
        record = record_from_mapping(mapping)
        if record is not None:
            records.append(_reveal_tokens(record, codec))
    return records


# ── 来源三 / 四：旧快照文件 ─────────────────────────────────────────────────


def _load_snapshot_data(path: Path) -> Any:
    text = path.read_text(encoding="utf-8")
    suffix = path.suffix.lower()
    if suffix in (".yaml", ".yml"):
        try:
            import yaml  # type: ignore[import-untyped]
        except Exception:  # noqa: BLE001 - 无 PyYAML 时跳过旧快照
            logger.info("bettermas.signflow: 未安装 PyYAML，跳过 %s", path)
            return None
        return yaml.safe_load(text)
    return json.loads(text)


def _legacy_mapping_to_record(
    uid: str,
    raw: dict[str, Any],
    codec: SecretCodec,
) -> AccountRecord | None:
    """兼容旧快照里 ``GameSignAccount`` 包装与 PascalCase / snake_case 字段。"""

    payload = dict(raw)
    payload.setdefault("uid", uid)
    record = record_from_mapping(payload)
    if record is None:
        return None
    return _reveal_tokens(record, codec)


def load_from_legacy_file(
    path: str | Path, codec: SecretCodec
) -> list[AccountRecord]:
    file_path = Path(path)
    if not file_path.is_file():
        return []
    try:
        raw = _load_snapshot_data(file_path)
    except Exception as error:  # noqa: BLE001 - 旧文件格式异常直接跳过
        logger.warning("bettermas.signflow: 读取旧快照 %s 失败：%s", file_path, error)
        return []
    if not isinstance(raw, dict):
        return []
    data = raw.get("data", raw)
    if not isinstance(data, dict):
        return []

    entries: list[tuple[str, dict[str, Any]]] = []
    if isinstance(data.get("GameSignAccount"), dict):
        # 单个账号的平铺结构
        uid = str(raw.get("uid") or raw.get("id") or "")
        entries.append((uid, data["GameSignAccount"]))
    else:
        for key, value in data.items():
            if not isinstance(value, dict):
                continue
            group = value.get("GameSignAccount")
            mapping = group if isinstance(group, dict) else value
            entries.append((str(key), mapping))

    records: list[AccountRecord] = []
    for uid, mapping in entries:
        if not uid:
            continue
        record = _legacy_mapping_to_record(uid, mapping, codec)
        if record is not None:
            records.append(record)
    return records


# ── 旧版本签到缓存（last_sign.json / GameSignResult.json） ────────────────────


def _parse_legacy_datetime(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    # 旧 YAML 的 LastSignDate 可能是 '1999-12-31T16:00:00Z' 之类的占位时间；
    # 1999/2000 年的占位值不视为有效签到时间。
    if text.startswith(("1999-", "2000-", "2000/")):
        return ""
    try:
        parsed = datetime.fromisoformat(text.replace("/", "-").replace("Z", "+00:00"))
        if parsed.year <= 2000:
            return ""
        return iso(parsed.astimezone()) if parsed.tzinfo else text
    except ValueError:
        return text


def load_legacy_last_sign(path: str | Path) -> dict[str, str]:
    """读取独立 SignFlow 的 ``last_sign.json``，返回 account_uid -> 完成时间。"""

    file_path = Path(path)
    try:
        raw = json.loads(file_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    finished = _parse_legacy_datetime(raw.get("finished_at"))
    if not finished:
        return {}
    result: dict[str, str] = {}
    for item in raw.get("results") or []:
        if not isinstance(item, dict):
            continue
        uid = str(item.get("account_uid") or "").strip()
        if uid:
            result[uid] = finished
    return result


def load_legacy_result_cache(path: str | Path) -> dict[str, str]:
    """读取 5.9 / 5.10b1 宿主 ``GameSignResult.json`` 中的账号签到缓存。"""

    file_path = Path(path)
    try:
        raw = json.loads(file_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    date_value = _parse_legacy_datetime(raw.get("date"))
    if not date_value:
        return {}
    result_map = raw.get("result")
    if not isinstance(result_map, dict):
        return {}
    return {
        str(uid).strip(): date_value
        for uid, value in result_map.items()
        if str(uid).strip() and value not in (None, "", False, {}, [])
    }


def _apply_legacy_cache(
    records: list[AccountRecord],
    signflow_accounts_file: str | Path | None,
    legacy_config_dir: Path | None,
) -> dict[str, Any]:
    cache: dict[str, Any] = {}
    if not records:
        return cache
    last_sign: dict[str, str] = {}
    if signflow_accounts_file:
        source_dir = Path(signflow_accounts_file).parent
        last_sign.update(load_legacy_last_sign(source_dir / "last_sign.json"))
    if legacy_config_dir:
        last_sign.update(load_legacy_result_cache(legacy_config_dir / "GameSignResult.json"))
    if not last_sign:
        return cache
    cache["lastSignAccounts"] = len(last_sign)
    filled = 0
    for record in records:
        if record.last_signed_on:
            continue
        value = last_sign.get(record.uid)
        if not value and len(records) == 1 and len(last_sign) == 1:
            value = next(iter(last_sign.values()))
        if value:
            record.last_signed_on = value
            filled += 1
    cache["filledLastSignedOn"] = filled
    return cache


# ── 入口 ────────────────────────────────────────────────────────────────────


def _normalize_dir(value: str | Path | None) -> Path | None:
    if not value:
        return None
    path = Path(value)
    if path.suffix and not path.is_dir():
        return path.parent
    return path


def migrate_accounts(
    base_dir: str | Path,
    accounts_store: AccountsStore,
    *,
    signflow_accounts_file: str | Path | None = None,
    host_config: Any = None,
    legacy_config_dir: str | Path | None = None,
    force: bool = False,
    write_marker_file: bool = True,
    now: datetime | None = None,
) -> MigrationReport:
    """首次启用时扫描旧来源并合并账号；写完当前版本标记后直接跳过。"""

    report = MigrationReport(forced=bool(force))
    marker = read_marker(base_dir)
    marker_schema = 0
    if marker is not None:
        report.already_done = True
        report.source = str(marker.get("source") or "")
        try:
            marker_schema = int(marker.get("schema") or 0)
            report.total = int(marker.get("total") or 0)
        except (TypeError, ValueError):
            marker_schema = 0
            report.total = 0
        if not force and marker_schema >= MARKER_SCHEMA:
            report.imported = 0
            return report

    codec = accounts_store.codec
    legacy_dir = _normalize_dir(legacy_config_dir)
    # 记录所有出现过/已迁入过的账号 uid：账号被用户删除后，后续手动重扫
    # 即使旧来源里仍有它，也不会被重新复活；旧来源新增的 uid 仍可接管。
    store_uids = {record.uid for record in accounts_store.all() if record.uid}
    known_raw = marker.get("known_uids") if isinstance(marker, dict) else None
    known_uids: set[str] = set(store_uids)
    if isinstance(known_raw, list):
        known_uids.update(str(uid).strip() for uid in known_raw if str(uid).strip())

    sources: list[tuple[str, Any]] = []
    if signflow_accounts_file:
        sources.append(("signflow", lambda: load_from_signflow(signflow_accounts_file, codec)))
    if host_config is not None:
        sources.append(("host-config", lambda: load_from_host_config(host_config, codec)))
    if legacy_dir is not None:
        sources.append(
            (
                "legacy-yaml",
                lambda: load_from_legacy_file(legacy_dir / "game_sign_accounts.yaml", codec),
            )
        )
        sources.append(
            (
                "legacy-json",
                lambda: load_from_legacy_file(legacy_dir / "GameSignAccounts.json", codec),
            )
        )

    combined: dict[str, AccountRecord] = {}
    for name, loader in sources:
        try:
            records = loader()
        except Exception:  # noqa: BLE001 - 单个来源异常继续尝试下一个
            logger.exception("bettermas.signflow: 迁移来源 %s 读取异常", name)
            records = []
        report.tried.append({"source": name, "count": len(records)})
        if records:
            report.sources.append(name)
        for record in records:
            if record.uid and record.uid not in combined:
                combined[record.uid] = record

    loaded = list(combined.values())
    if not loaded:
        report.total = 0
        return report

    candidates = [
        record
        for record in loaded
        if record.uid in store_uids or record.uid not in known_uids
    ]
    report.cache = _apply_legacy_cache(
        candidates, signflow_accounts_file, legacy_dir
    )
    report.source = "+".join(report.sources) if report.sources else report.source
    report.total = len(loaded)
    report.imported = accounts_store.merge_records(
        candidates,
        replace_tokens=bool(force),
        preserve_existing=not force,
    )
    known_uids.update(record.uid for record in loaded if record.uid)
    known_uids.update(record.uid for record in accounts_store.all() if record.uid)
    if write_marker_file:
        try:
            write_marker(
                base_dir,
                {
                    "schema": MARKER_SCHEMA,
                    "source": report.source,
                    "sources": list(report.sources),
                    "at": iso(now or now_utc8()),
                    "imported": report.imported,
                    "total": report.total,
                    "known_uids": sorted(known_uids),
                    "cache": dict(report.cache),
                },
            )
            report.marker_written = True
        except OSError as error:
            logger.warning("bettermas.signflow: 写入迁移标记失败：%s", error)
    return report