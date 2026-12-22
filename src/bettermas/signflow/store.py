"""signflow 账本落盘：``state.json`` 的读取、归一化、换日滚动与原子写入。

文件位置：``<宿主 data>/bettermas/signflow/state.json``。
读取容错（不存在 / 损坏 / 脏字段一律归一化或丢弃），写入先写临时文件再
``os.replace``，避免中途异常留下半截 JSON。
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
from datetime import date, datetime
from pathlib import Path
from typing import Any

from .state import (
    DEFAULT_MAX_ATTEMPTS,
    MAX_ERROR_LENGTH,
    MAX_HISTORY,
    STATE_PENDING,
    STATES,
    WAIT_KINDS,
    GameResult,
    clamp_attempts,
    count_results,
    iso,
    parse_iso,
)

logger = logging.getLogger("bettermas.signflow.store")

STORE_FILE = "state.json"
STORE_VERSION = 2


def new_store() -> dict[str, Any]:
    return {
        "version": STORE_VERSION,
        "updatedAt": None,
        "migrations": {},
        "targets": {},
    }


def new_record(period: str, max_attempts: int = DEFAULT_MAX_ATTEMPTS) -> dict[str, Any]:
    return {
        "period": period,
        "state": STATE_PENDING,
        "attempt": 0,
        "maxAttempts": clamp_attempts(max_attempts),
        "runId": "",
        "startedAt": None,
        "finishedAt": None,
        "nextRetryAt": None,
        "waitKind": "",
        "waitUntil": None,
        "errorCode": "",
        "error": "",
        "results": [],
        "lastSuccessAt": None,
        "history": [],
    }


def _normalize_results(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw:
        result = GameResult.from_dict(item)
        if result is not None:
            out.append(result.to_dict())
    return out


def _normalize_history(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw[-MAX_HISTORY:]:
        if not isinstance(item, dict):
            continue
        try:
            attempt = max(0, int(item.get("attempt") or 0))
        except (TypeError, ValueError):
            attempt = 0
        try:
            ok = max(0, int(item.get("ok") or 0))
            total = max(0, int(item.get("total") or 0))
        except (TypeError, ValueError):
            ok, total = 0, 0
        out.append(
            {
                "period": str(item.get("period") or "")[:32],
                "state": str(item.get("state") or "")[:16],
                "attempt": attempt,
                "at": iso(parse_iso(item.get("at"))),
                "ok": ok,
                "total": total,
            }
        )
    return out


def normalize_record(
    raw: Any, *, max_attempts: int = DEFAULT_MAX_ATTEMPTS
) -> dict[str, Any] | None:
    """把账本里的一条记录归一化；缺周期或格式错误的记录返回 None。"""

    if not isinstance(raw, dict):
        return None
    period = str(raw.get("period") or "").strip()
    if not period:
        return None
    try:
        date.fromisoformat(period)
    except ValueError:
        return None

    state = str(raw.get("state") or STATE_PENDING).strip().lower()
    if state not in STATES:
        state = STATE_PENDING
    try:
        attempt = max(0, int(raw.get("attempt") or 0))
    except (TypeError, ValueError):
        attempt = 0
    wait_kind = str(raw.get("waitKind") or "").strip().lower()
    if wait_kind not in WAIT_KINDS:
        wait_kind = ""

    return {
        "period": period,
        "state": state,
        "attempt": attempt,
        "maxAttempts": clamp_attempts(raw.get("maxAttempts"), max_attempts),
        "runId": str(raw.get("runId") or "")[:64],
        "startedAt": iso(parse_iso(raw.get("startedAt"))),
        "finishedAt": iso(parse_iso(raw.get("finishedAt"))),
        "nextRetryAt": iso(parse_iso(raw.get("nextRetryAt"))),
        "waitKind": wait_kind,
        "waitUntil": iso(parse_iso(raw.get("waitUntil"))),
        "errorCode": str(raw.get("errorCode") or "")[:32],
        "error": str(raw.get("error") or "")[:MAX_ERROR_LENGTH],
        "results": _normalize_results(raw.get("results")),
        "lastSuccessAt": iso(parse_iso(raw.get("lastSuccessAt"))),
        "history": _normalize_history(raw.get("history")),
    }


def normalize_store(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return new_store()
    targets_raw = raw.get("targets")
    targets: dict[str, Any] = {}
    if isinstance(targets_raw, dict):
        for key, value in targets_raw.items():
            record = normalize_record(value)
            if record is not None and str(key).strip():
                targets[str(key).strip()] = record
    migrations_raw = raw.get("migrations")
    migrations = (
        {str(k): str(v) for k, v in migrations_raw.items()}
        if isinstance(migrations_raw, dict)
        else {}
    )
    return {
        "version": STORE_VERSION,
        "updatedAt": iso(parse_iso(raw.get("updatedAt"))),
        "migrations": migrations,
        "targets": targets,
    }


def load_store(directory: str | os.PathLike[str]) -> dict[str, Any]:
    """读取账本；文件不存在或损坏时回退为空账本，不阻断插件。"""

    path = Path(directory) / STORE_FILE
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return new_store()
    except (OSError, ValueError) as error:
        logger.warning("bettermas.signflow: 账本文件无法读取（%s）：%s", path, error)
        return new_store()
    return normalize_store(raw)


def save_store(directory: str | os.PathLike[str], store: dict[str, Any]) -> None:
    """原子写入账本（临时文件 + os.replace）。"""

    folder = Path(directory)
    folder.mkdir(parents=True, exist_ok=True)
    payload = normalize_store(store)
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    fd, temp_name = tempfile.mkstemp(
        prefix=".signflow_state.", suffix=".tmp", dir=str(folder)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.replace(temp_name, folder / STORE_FILE)
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


def history_entry(record: dict[str, Any], at: datetime | None = None) -> dict[str, Any]:
    """把一条周期记录压成历史摘要。"""

    results = record.get("results") if isinstance(record.get("results"), list) else []
    ok, total = count_results(results)
    return {
        "period": str(record.get("period") or ""),
        "state": str(record.get("state") or ""),
        "attempt": int(record.get("attempt") or 0),
        "at": iso(at) or record.get("finishedAt"),
        "ok": ok,
        "total": total,
    }


def roll_record(
    record: dict[str, Any] | None,
    period: str,
    max_attempts: int,
    now: datetime,
) -> dict[str, Any]:
    """返回属于 ``period`` 的记录：换日时旧周期压入 history 并新建 pending 记录。"""

    if record is None:
        return new_record(period, max_attempts)
    if record.get("period") == period:
        updated = dict(record)
        updated["maxAttempts"] = clamp_attempts(max_attempts)
        return updated

    fresh = new_record(period, max_attempts)
    fresh["lastSuccessAt"] = record.get("lastSuccessAt")
    history = _normalize_history(record.get("history"))
    attempted = int(record.get("attempt") or 0) > 0 or record.get("state") not in (
        STATE_PENDING,
        "",
        None,
    )
    if attempted:
        history.append(history_entry(record, now))
    fresh["history"] = history[-MAX_HISTORY:]
    return fresh