from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .state import UTC8, iso, now_utc8, parse_iso

logger = logging.getLogger("bettermas.signflow.refresh_state")

REFRESH_STATE_FILE = "credential_refresh_state.json"
REFRESH_STATE_VERSION = 1
AUTO_REFRESH_COOLDOWN_SECONDS = 12 * 3600
AUTO_REFRESH_FAILURE_BASE_SECONDS = 3600
AUTO_REFRESH_FAILURE_MAX_SECONDS = 12 * 3600
MAX_MESSAGE_LENGTH = 200


def _aware(value: datetime | None) -> datetime:
    if value is None:
        return now_utc8()
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC8)
    return value


def _normalize_entry(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    try:
        failure_count = max(0, int(raw.get("failureCount") or 0))
    except (TypeError, ValueError):
        failure_count = 0
    return {
        "lastAttemptAt": iso(parse_iso(raw.get("lastAttemptAt"))),
        "lastSuccessAt": iso(parse_iso(raw.get("lastSuccessAt"))),
        "lastFailureAt": iso(parse_iso(raw.get("lastFailureAt"))),
        "failureCount": failure_count,
        "nextAllowedAt": iso(parse_iso(raw.get("nextAllowedAt"))),
        "lastMessage": str(raw.get("lastMessage") or "")[:MAX_MESSAGE_LENGTH],
    }


class CredentialRefreshStateStore:
    """记录凭据刷新时间与失败退避，避免自动刷新过频或连续重试。"""

    def __init__(self, data_dir: str | Path) -> None:
        self._data_dir = Path(data_dir)
        self._file = self._data_dir / REFRESH_STATE_FILE
        self._lock = threading.RLock()
        self._entries: dict[str, dict[str, dict[str, Any]]] = {}
        self.load()

    @property
    def file_path(self) -> Path:
        return self._file

    def load(self) -> None:
        with self._lock:
            self._entries = {}
            try:
                raw = json.loads(self._file.read_text(encoding="utf-8"))
            except FileNotFoundError:
                return
            except Exception:  # noqa: BLE001
                logger.warning(
                    "bettermas.signflow: 读取凭据刷新状态文件失败，将重新开始记录",
                    exc_info=True,
                )
                return
            entries = raw.get("entries") if isinstance(raw, dict) else None
            if not isinstance(entries, dict):
                return
            for uid, fields in entries.items():
                if not isinstance(fields, dict):
                    continue
                clean_uid = str(uid or "").strip()
                if not clean_uid:
                    continue
                for field, entry in fields.items():
                    clean_field = str(field or "").strip()
                    if not clean_field or not isinstance(entry, dict):
                        continue
                    self._entries.setdefault(clean_uid, {})[clean_field] = (
                        _normalize_entry(entry)
                    )

    def save(self) -> None:
        with self._lock:
            self._data_dir.mkdir(parents=True, exist_ok=True)
            payload = {
                "version": REFRESH_STATE_VERSION,
                "entries": self._entries,
            }
            text = json.dumps(payload, ensure_ascii=False, indent=2)
            fd, temp_name = tempfile.mkstemp(
                prefix=".credential_refresh_state.",
                suffix=".tmp",
                dir=str(self._data_dir),
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                    handle.write(text)
                os.replace(temp_name, self._file)
            except Exception:
                try:
                    os.unlink(temp_name)
                except OSError:
                    pass
                raise

    def _entry(self, uid: str, field: str) -> dict[str, Any]:
        return self._entries.get(uid, {}).get(field, {})

    def entry(self, uid: str, field: str) -> dict[str, Any]:
        with self._lock:
            return dict(self._entry(uid, field))

    def should_attempt(
        self, uid: str, field: str, now: datetime | None = None
    ) -> bool:
        now = _aware(now)
        with self._lock:
            entry = self._entry(uid, field)
            if not entry:
                return True
            next_allowed = parse_iso(entry.get("nextAllowedAt"))
            if next_allowed is not None and now < next_allowed:
                return False
            last_success = parse_iso(entry.get("lastSuccessAt"))
            if last_success is not None and (
                now - last_success
            ).total_seconds() < AUTO_REFRESH_COOLDOWN_SECONDS:
                return False
            return True

    def record_success(
        self,
        uid: str,
        field: str,
        now: datetime | None = None,
        message: str = "",
    ) -> None:
        now = _aware(now)
        with self._lock:
            entry = self._entries.setdefault(uid, {}).setdefault(field, {})
            entry.update(
                {
                    "lastAttemptAt": iso(now),
                    "lastSuccessAt": iso(now),
                    "lastFailureAt": None,
                    "failureCount": 0,
                    "nextAllowedAt": iso(
                        now + timedelta(seconds=AUTO_REFRESH_COOLDOWN_SECONDS)
                    ),
                    "lastMessage": str(message or "")[:MAX_MESSAGE_LENGTH],
                }
            )
            self._save_safely()

    def record_failure(
        self,
        uid: str,
        field: str,
        now: datetime | None = None,
        message: str = "",
    ) -> None:
        now = _aware(now)
        with self._lock:
            entry = self._entries.setdefault(uid, {}).setdefault(field, {})
            try:
                previous = int(entry.get("failureCount") or 0)
            except (TypeError, ValueError):
                previous = 0
            failure_count = previous + 1
            delay = min(
                AUTO_REFRESH_FAILURE_MAX_SECONDS,
                AUTO_REFRESH_FAILURE_BASE_SECONDS * (2 ** min(failure_count - 1, 6)),
            )
            entry.update(
                {
                    "lastAttemptAt": iso(now),
                    "lastFailureAt": iso(now),
                    "failureCount": failure_count,
                    "nextAllowedAt": iso(now + timedelta(seconds=delay)),
                    "lastMessage": str(message or "")[:MAX_MESSAGE_LENGTH],
                }
            )
            self._save_safely()

    def remove_account(self, uid: str) -> None:
        with self._lock:
            if uid in self._entries:
                self._entries.pop(uid, None)
                self._save_safely()

    def _save_safely(self) -> None:
        try:
            self.save()
        except Exception:  # noqa: BLE001
            logger.warning(
                "bettermas.signflow: 保存凭据刷新状态文件失败", exc_info=True
            )
