"""登录成功后临时暂存的凭据引用：Token 明文不返回浏览器。

扫码 / 短信登录成功时，后端可以把 Token 直接写入已存在账号；新建账号尚未
保存时，则把 Token 暂存在进程内存里，只向前端返回一次性的 ``credentialId``，
保存账号时再换回明文。暂存条目带有效期且取出即失效。
"""

from __future__ import annotations

import secrets
import threading
import time
from collections.abc import Mapping


class PendingTokenStore:
    """线程安全的内存暂存区：``credentialId -> (tokenField, token)``。"""

    def __init__(self, *, ttl: float = 600.0) -> None:
        self._ttl = float(ttl)
        self._items: dict[str, tuple[str, str, float]] = {}
        self._lock = threading.Lock()

    def _cleanup_locked(self) -> None:
        now = time.monotonic()
        expired = [key for key, item in self._items.items() if item[2] <= now]
        for key in expired:
            self._items.pop(key, None)

    def put(self, field_name: str, token: str) -> str:
        field = str(field_name or "").strip()
        value = str(token or "")
        if not field or not value:
            raise ValueError("登录凭据为空")
        credential_id = secrets.token_urlsafe(24)
        with self._lock:
            self._cleanup_locked()
            if len(self._items) >= 32:
                # 会话很少，超出上限时淘汰最早到期的条目。
                oldest = min(self._items, key=lambda key: self._items[key][2])
                self._items.pop(oldest, None)
            self._items[credential_id] = (field, value, time.monotonic() + self._ttl)
        return credential_id

    def pop(self, credential_id: str) -> tuple[str, str] | None:
        key = str(credential_id or "").strip()
        if not key:
            return None
        with self._lock:
            self._cleanup_locked()
            item = self._items.pop(key, None)
        if item is None:
            return None
        return item[0], item[1]

    def pop_fields(self, field_to_id: Mapping[str, str]) -> dict[str, str]:
        """原子取出多个字段的暂存 Token：先全部校验，全部通过后才一起消费。"""

        requested: dict[str, str] = {}
        for field_name, credential_id in field_to_id.items():
            field = str(field_name or "").strip()
            key = str(credential_id or "").strip()
            if field and key:
                requested[field] = key
        if not requested:
            return {}
        with self._lock:
            self._cleanup_locked()
            resolved: dict[str, str] = {}
            seen_ids: set[str] = set()
            for field, key in requested.items():
                item = self._items.get(key)
                if item is None:
                    raise ValueError("登录凭据已过期，请重新扫码或获取验证码")
                item_field, item_token, _expires = item
                if item_field != field:
                    raise ValueError("登录凭据与凭据字段不匹配")
                if key in seen_ids:
                    raise ValueError("登录凭据被重复使用")
                seen_ids.add(key)
                resolved[field] = item_token
            for key in seen_ids:
                self._items.pop(key, None)
            return resolved

    def peek(self, credential_id: str) -> tuple[str, str] | None:
        key = str(credential_id or "").strip()
        if not key:
            return None
        with self._lock:
            self._cleanup_locked()
            item = self._items.get(key)
        if item is None:
            return None
        return item[0], item[1]

    def __len__(self) -> int:
        with self._lock:
            self._cleanup_locked()
            return len(self._items)


__all__ = ["PendingTokenStore"]