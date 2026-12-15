"""UAC 提权助手：读取 JSON 设置并写入 Winlogon / LSA。

由插件后端以 ``pythonw.exe apply_helper.py <payload> <result>`` 启动，必须独立运行，
不导入 AUTO-MAS 宿主模块。密码只存在于临时 JSON 和本进程内存中，结果文件不包含密码。
"""

from __future__ import annotations

import ctypes
import json
import os
import sys
import winreg
from ctypes import wintypes
from typing import Any

WINLOGON_KEY = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon"
POLICY_GET_PRIVATE_INFORMATION = 0x00000004
POLICY_CREATE_SECRET = 0x00000020
STATUS_OBJECT_NAME_NOT_FOUND = 0xC0000034
STATUS_ACCESS_DENIED = 0xC0000022


class _LsaUnicodeString(ctypes.Structure):
    _fields_ = [
        ("Length", ctypes.c_ushort),
        ("MaximumLength", ctypes.c_ushort),
        ("Buffer", ctypes.c_void_p),
    ]


class _LsaObjectAttributes(ctypes.Structure):
    _fields_ = [
        ("Length", ctypes.c_ulong),
        ("RootDirectory", ctypes.c_void_p),
        ("ObjectName", ctypes.c_void_p),
        ("Attributes", ctypes.c_ulong),
        ("SecurityDescriptor", ctypes.c_void_p),
        ("SecurityQualityOfService", ctypes.c_void_p),
    ]


_advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
_advapi32.LsaOpenPolicy.argtypes = [
    ctypes.c_void_p,
    ctypes.POINTER(_LsaObjectAttributes),
    ctypes.c_ulong,
    ctypes.POINTER(ctypes.c_void_p),
]
_advapi32.LsaOpenPolicy.restype = ctypes.c_long
_advapi32.LsaRetrievePrivateData.argtypes = [
    ctypes.c_void_p,
    ctypes.POINTER(_LsaUnicodeString),
    ctypes.POINTER(ctypes.POINTER(_LsaUnicodeString)),
]
_advapi32.LsaRetrievePrivateData.restype = ctypes.c_long
_advapi32.LsaStorePrivateData.argtypes = [
    ctypes.c_void_p,
    ctypes.POINTER(_LsaUnicodeString),
    ctypes.POINTER(_LsaUnicodeString),
]
_advapi32.LsaStorePrivateData.restype = ctypes.c_long
_advapi32.LsaFreeMemory.argtypes = [ctypes.c_void_p]
_advapi32.LsaFreeMemory.restype = ctypes.c_long
_advapi32.LsaClose.argtypes = [ctypes.c_void_p]
_advapi32.LsaClose.restype = ctypes.c_long


def _lsa_key(name: str) -> tuple[_LsaUnicodeString, ctypes.Array]:
    """构造 LSA 密钥名，并返回保持生命周期的缓冲区。"""
    buffer = ctypes.create_unicode_buffer(name)
    key = _LsaUnicodeString()
    key.Length = len(name) * ctypes.sizeof(ctypes.c_wchar)
    key.MaximumLength = key.Length + ctypes.sizeof(ctypes.c_wchar)
    key.Buffer = ctypes.cast(buffer, ctypes.c_void_p)
    return key, buffer


def _ntstatus(value: int) -> int:
    """把 c_long 的 NTSTATUS 转成无符号 32 位，便于和 0xC00000xx 比较。"""
    return int(value) & 0xFFFFFFFF


def _open_policy(access: int) -> ctypes.c_void_p:
    """打开本机 LSA 策略句柄；调用方负责 LsaClose。"""
    attrs = _LsaObjectAttributes()
    attrs.Length = ctypes.sizeof(attrs)
    handle = ctypes.c_void_p()
    status = _advapi32.LsaOpenPolicy(
        None, ctypes.byref(attrs), access, ctypes.byref(handle)
    )
    if status != 0:
        raise OSError(f"LsaOpenPolicy 失败：0x{_ntstatus(status):08X}")
    return handle


def _read_secret(name: str = "DefaultPassword") -> str | None:
    """读取 LSA 机密；不存在返回 None，权限不足抛 OSError。"""
    key, _buffer = _lsa_key(name)
    handle = _open_policy(POLICY_GET_PRIVATE_INFORMATION)
    try:
        data = ctypes.POINTER(_LsaUnicodeString)()
        status = _advapi32.LsaRetrievePrivateData(
            handle, ctypes.byref(key), ctypes.byref(data)
        )
        if _ntstatus(status) == STATUS_OBJECT_NAME_NOT_FOUND:
            return None
        if status != 0:
            if _ntstatus(status) == STATUS_ACCESS_DENIED:
                raise PermissionError("读取 LSA 密钥需要管理员权限")
            raise OSError(f"LsaRetrievePrivateData 失败：0x{_ntstatus(status):08X}")
        if not data:
            return None
        try:
            return ctypes.wstring_at(
                data.contents.Buffer, data.contents.Length // 2
            )
        finally:
            _advapi32.LsaFreeMemory(data)
    finally:
        _advapi32.LsaClose(handle)


def _store_secret(password: str, name: str = "DefaultPassword") -> None:
    """把密码写入 LSA 私有数据；注册表不保存明文。"""
    key, _key_buffer = _lsa_key(name)
    data_buffer = ctypes.create_unicode_buffer(password)
    data = _LsaUnicodeString()
    data.Length = len(password) * ctypes.sizeof(ctypes.c_wchar)
    data.MaximumLength = data.Length + ctypes.sizeof(ctypes.c_wchar)
    data.Buffer = ctypes.cast(data_buffer, ctypes.c_void_p)
    handle = _open_policy(POLICY_CREATE_SECRET)
    try:
        status = _advapi32.LsaStorePrivateData(
            handle, ctypes.byref(key), ctypes.byref(data)
        )
        if status != 0:
            raise OSError(f"LsaStorePrivateData 失败：0x{_ntstatus(status):08X}")
    finally:
        _advapi32.LsaClose(handle)


def _delete_secret(name: str = "DefaultPassword") -> None:
    """删除 LSA 私有数据；不存在时保持静默。"""
    key, _key_buffer = _lsa_key(name)
    handle = _open_policy(POLICY_CREATE_SECRET)
    try:
        status = _advapi32.LsaStorePrivateData(handle, ctypes.byref(key), None)
        if status != 0 and _ntstatus(status) != STATUS_OBJECT_NAME_NOT_FOUND:
            raise OSError(f"LsaStorePrivateData(delete) 失败：0x{_ntstatus(status):08X}")
    finally:
        _advapi32.LsaClose(handle)


def _read_winlogon() -> dict[str, str]:
    """读取与自动登录相关的注册表值。"""
    values = {
        "AutoAdminLogon": "",
        "DefaultUserName": "",
        "DefaultDomainName": "",
        "DefaultPassword": "",
    }
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, WINLOGON_KEY) as key:
        for name in values:
            try:
                value, _ = winreg.QueryValueEx(key, name)
                values[name] = str(value or "")
            except FileNotFoundError:
                values[name] = ""
    return values


_secur32 = ctypes.WinDLL("secur32", use_last_error=True)
_secur32.GetUserNameExW.argtypes = [
    ctypes.c_int,
    wintypes.LPWSTR,
    ctypes.POINTER(wintypes.ULONG),
]
_secur32.GetUserNameExW.restype = wintypes.BOOLEAN

_NAME_SAM_COMPATIBLE = 2


def _current_account() -> tuple[str, str]:
    """读取当前 Windows 登录账户，返回 (用户名, 域)。"""
    size = wintypes.ULONG(0)
    _secur32.GetUserNameExW(_NAME_SAM_COMPATIBLE, None, ctypes.byref(size))
    if size.value:
        buffer = ctypes.create_unicode_buffer(size.value)
        if _secur32.GetUserNameExW(
            _NAME_SAM_COMPATIBLE, buffer, ctypes.byref(size)
        ):
            full = buffer.value.strip()
            if "\\" in full:
                domain, user = full.split("\\", 1)
                if user:
                    return user, domain
            elif full:
                return full, os.environ.get("USERDOMAIN", "").strip()
    return (
        os.environ.get("USERNAME", "").strip(),
        os.environ.get("USERDOMAIN", "").strip(),
    )


def _read_status() -> dict[str, Any]:
    """组装返回给插件的状态；不包含密码明文。"""
    values = _read_winlogon()
    secret: bool | None
    try:
        secret = bool(_read_secret())
    except OSError:
        secret = None
    current_user, current_domain = _current_account()
    return {
        "enabled": values["AutoAdminLogon"].strip() == "1",
        "userName": values["DefaultUserName"],
        "domain": values["DefaultDomainName"],
        "currentUserName": current_user,
        "currentDomain": current_domain,
        "secretSaved": secret,
        "legacyPassword": bool(values["DefaultPassword"]),
    }


def _normalize_account(user_name: str, domain: str) -> tuple[str, str]:
    """拆分 DOMAIN\\user，并在域为空时使用本机计算机名。"""
    user_name = user_name.strip()
    domain = domain.strip()
    slash = user_name.find("\\")
    if 0 < slash < len(user_name) - 1:
        if not domain:
            domain = user_name[:slash].strip()
        user_name = user_name[slash + 1 :].strip()
    if not user_name:
        raise ValueError("用户名格式不正确")
    if not domain:
        domain = os.environ.get("COMPUTERNAME", "").strip()
    return user_name, domain


def _write_winlogon(user_name: str, domain: str, enabled: bool) -> None:
    """写入 Winlogon；启用时最后打开开关，失败时由调用方清理 LSA。"""
    with winreg.OpenKey(
        winreg.HKEY_LOCAL_MACHINE,
        WINLOGON_KEY,
        0,
        winreg.KEY_SET_VALUE | winreg.KEY_QUERY_VALUE,
    ) as key:
        if user_name:
            winreg.SetValueEx(key, "DefaultUserName", 0, winreg.REG_SZ, user_name)
        if domain:
            winreg.SetValueEx(key, "DefaultDomainName", 0, winreg.REG_SZ, domain)
        try:
            winreg.DeleteValue(key, "DefaultPassword")
        except FileNotFoundError:
            pass
        winreg.SetValueEx(
            key, "AutoAdminLogon", 0, winreg.REG_SZ, "1" if enabled else "0"
        )


def apply(payload: dict[str, Any]) -> dict[str, Any]:
    """应用设置；返回包含状态的结果字典。"""
    enabled = bool(payload.get("enabled", True))
    user_name = str(payload.get("userName", "") or "")
    domain = str(payload.get("domain", "") or "")
    password = str(payload.get("password", "") or "")

    if not enabled:
        _write_winlogon(user_name.strip(), domain.strip(), False)
        try:
            _delete_secret()
        except OSError:
            pass
        return {
            "ok": True,
            "message": "已停用自动登录，并删除本机保存的密码密钥。",
            "data": _read_status(),
        }

    user_name, domain = _normalize_account(user_name, domain)
    if not password:
        password = _read_secret() or ""
        if not password:
            raise ValueError("请输入密码（当前没有已保存的密码密钥）")

    _store_secret(password)
    try:
        _write_winlogon(user_name, domain, True)
    except Exception:
        try:
            _delete_secret()
        except Exception:
            pass
        raise
    return {
        "ok": True,
        "message": "已启用自动登录，更改将在下次注销或重启后生效。",
        "data": _read_status(),
    }


def main() -> int:
    """命令行入口：argv[1] 为设置 JSON，argv[2] 为结果 JSON。"""
    if len(sys.argv) != 3:
        return 2
    payload_path, result_path = sys.argv[1], sys.argv[2]
    try:
        with open(payload_path, "r", encoding="utf-8") as file:
            payload = json.load(file)
        result = apply(payload)
    except Exception as error:
        result = {"ok": False, "message": f"{type(error).__name__}: {error}"}
    try:
        with open(result_path, "w", encoding="utf-8") as file:
            json.dump(result, file, ensure_ascii=False)
    except Exception:
        pass
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())