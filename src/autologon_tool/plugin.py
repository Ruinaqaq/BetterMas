"""自动登录插件的后端：状态读取、设置页应用与独立设置工具。

设计取舍：
- 密码不写入插件配置、日志或前端状态；设置页提交后只写入本机 LSA。
- 应用设置需要管理员权限：由内置 helper 通过 UAC 提权执行，密码放在临时 JSON
  文件中而不是命令行；helper 完成后立即删除临时目录。
- 保留随包 AutoLogon.exe 作为独立设置工具，便于排障和离线使用。
"""

from __future__ import annotations

import ctypes
import json
import os
import shutil
import sys
import tempfile
import uuid
from ctypes import wintypes
from pathlib import Path
from typing import Annotated, Any

from auto_mas_core import (
    BasePlugin,
    ConfigGroup,
    JsonListString,
    PluginConfig,
    UiVisibility,
    plugin_route,
    ui,
)
from pydantic import Field

WINLOGON_KEY = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon"
PASSWORDLESS_KEY = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\PasswordLess\Device"
POLICY_GET_PRIVATE_INFORMATION = 0x00000004
POLICY_CREATE_SECRET = 0x00000020
STATUS_OBJECT_NAME_NOT_FOUND = 0xC0000034
STATUS_ACCESS_DENIED = 0xC0000022
ERROR_CANCELLED = 1223
SEE_MASK_NOCLOSEPROCESS = 0x00000040
WAIT_TIMEOUT = 0x00000102
SW_HIDE = 0
UF_ACCOUNTDISABLE = 0x0002
UF_LOCKOUT = 0x0010
UF_DONT_EXPIRE_PASSWD = 0x10000
UF_SMARTCARD_REQUIRED = 0x40000
TIMEQ_FOREVER = 0xFFFFFFFF
NERR_SUCCESS = 0
NERR_BAD_USERNAME = 2202
NERR_USER_NOT_FOUND = 2221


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


class _ShellExecuteInfo(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("fMask", ctypes.c_ulong),
        ("hwnd", wintypes.HWND),
        ("lpVerb", wintypes.LPCWSTR),
        ("lpFile", wintypes.LPCWSTR),
        ("lpParameters", wintypes.LPCWSTR),
        ("lpDirectory", wintypes.LPCWSTR),
        ("nShow", ctypes.c_int),
        ("hInstApp", wintypes.HINSTANCE),
        ("lpIDList", ctypes.c_void_p),
        ("lpClass", wintypes.LPCWSTR),
        ("hkeyClass", wintypes.HKEY),
        ("dwHotKey", wintypes.DWORD),
        ("hIcon", wintypes.HANDLE),
        ("hProcess", wintypes.HANDLE),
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
_advapi32.LsaFreeMemory.argtypes = [ctypes.c_void_p]
_advapi32.LsaFreeMemory.restype = ctypes.c_long
_advapi32.LsaClose.argtypes = [ctypes.c_void_p]
_advapi32.LsaClose.restype = ctypes.c_long

_shell32 = ctypes.WinDLL("shell32", use_last_error=True)
_shell32.ShellExecuteW.argtypes = [
    wintypes.HWND,
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    ctypes.c_int,
]
_shell32.ShellExecuteW.restype = ctypes.c_void_p
_shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(_ShellExecuteInfo)]
_shell32.ShellExecuteExW.restype = wintypes.BOOL

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
_kernel32.WaitForSingleObject.restype = wintypes.DWORD
_kernel32.GetExitCodeProcess.argtypes = [
    wintypes.HANDLE,
    ctypes.POINTER(wintypes.DWORD),
]
_kernel32.GetExitCodeProcess.restype = wintypes.BOOL
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.CloseHandle.restype = wintypes.BOOL


class _UserInfo1(ctypes.Structure):
    """USER_INFO_1：用于读取账户标志与密码年龄。"""

    _fields_ = [
        ("usri1_name", wintypes.LPWSTR),
        ("usri1_password", wintypes.LPWSTR),
        ("usri1_password_age", wintypes.DWORD),
        ("usri1_priv", wintypes.DWORD),
        ("usri1_home_dir", wintypes.LPWSTR),
        ("usri1_comment", wintypes.LPWSTR),
        ("usri1_flags", wintypes.DWORD),
        ("usri1_script_path", wintypes.LPWSTR),
    ]


class _UserModalsInfo0(ctypes.Structure):
    """USER_MODALS_INFO_0：用于读取密码最长有效期。"""

    _fields_ = [
        ("usrmod0_min_passwd_len", wintypes.DWORD),
        ("usrmod0_max_passwd_age", wintypes.DWORD),
        ("usrmod0_min_passwd_age", wintypes.DWORD),
        ("usrmod0_force_logoff", wintypes.DWORD),
        ("usrmod0_password_hist_len", wintypes.DWORD),
    ]


_netapi32 = ctypes.WinDLL("netapi32", use_last_error=True)
_netapi32.NetUserGetInfo.argtypes = [
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    wintypes.DWORD,
    ctypes.POINTER(ctypes.c_void_p),
]
_netapi32.NetUserGetInfo.restype = wintypes.DWORD
_netapi32.NetUserModalsGet.argtypes = [
    wintypes.LPCWSTR,
    wintypes.DWORD,
    ctypes.POINTER(ctypes.c_void_p),
]
_netapi32.NetUserModalsGet.restype = wintypes.DWORD
_netapi32.NetApiBufferFree.argtypes = [ctypes.c_void_p]
_netapi32.NetApiBufferFree.restype = wintypes.DWORD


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


def _read_lsa_secret(name: str = "DefaultPassword") -> bool | None:
    """读取 LSA 机密是否存在；True/False 为确定结果，None 表示无权限或读取失败。"""
    key, _buffer = _lsa_key(name)
    attrs = _LsaObjectAttributes()
    attrs.Length = ctypes.sizeof(attrs)
    handle = ctypes.c_void_p()
    status = _advapi32.LsaOpenPolicy(
        None, ctypes.byref(attrs), POLICY_GET_PRIVATE_INFORMATION, ctypes.byref(handle)
    )
    if status != 0:
        if _ntstatus(status) == STATUS_OBJECT_NAME_NOT_FOUND:
            return False
        return None
    try:
        data = ctypes.POINTER(_LsaUnicodeString)()
        status = _advapi32.LsaRetrievePrivateData(
            handle, ctypes.byref(key), ctypes.byref(data)
        )
        if _ntstatus(status) == STATUS_OBJECT_NAME_NOT_FOUND:
            return False
        if status != 0 or not data:
            return None
        try:
            text = ctypes.wstring_at(data.contents.Buffer, data.contents.Length // 2)
            return bool(text)
        finally:
            _advapi32.LsaFreeMemory(data)
    finally:
        _advapi32.LsaClose(handle)


def _read_winlogon() -> tuple[dict[str, Any], str | None]:
    """读取 Winlogon 中与自动登录相关的值；不返回明文 DefaultPassword。"""
    import winreg

    values: dict[str, Any] = {
        "AutoAdminLogon": "",
        "DefaultUserName": "",
        "DefaultDomainName": "",
        "DefaultPassword": "",
    }
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, WINLOGON_KEY) as key:
            for name in values:
                try:
                    values[name], _ = winreg.QueryValueEx(key, name)
                except FileNotFoundError:
                    values[name] = ""
    except OSError as error:
        return values, f"读取 Winlogon 失败：{error}"
    return values, None


def _read_winlogon_extras() -> dict[str, Any]:
    """读取诊断用的额外值：AutoLogonCount 与 Windows Hello 无密码策略。"""
    import winreg

    extras: dict[str, Any] = {
        "autoLogonCount": None,
        "passwordLess": False,
        "passwordLessValue": None,
    }
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, WINLOGON_KEY) as key:
            try:
                value, _ = winreg.QueryValueEx(key, "AutoLogonCount")
            except FileNotFoundError:
                pass
            else:
                try:
                    extras["autoLogonCount"] = int(value)
                except (TypeError, ValueError):
                    pass
    except OSError:
        pass
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, PASSWORDLESS_KEY) as key:
            value, _ = winreg.QueryValueEx(key, "DevicePasswordLessBuildVersion")
        try:
            numeric = int(value)
        except (TypeError, ValueError):
            numeric = 0
        extras["passwordLess"] = numeric != 0
        extras["passwordLessValue"] = numeric
    except OSError:
        pass
    return extras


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
    if not domain or domain.lower() in (".", "localhost"):
        domain = os.environ.get("COMPUTERNAME", "").strip()
    return user_name, domain


def _account_state(user_name: str, domain: str) -> dict[str, Any]:
    """查询账户标志与密码有效期；无法查询时返回 unavailable。"""
    try:
        user_name, domain = _normalize_account(user_name, domain)
    except ValueError:
        return {"status": "notFound"}
    computer = os.environ.get("COMPUTERNAME", "").strip()
    if domain.lower() == "microsoftaccount":
        # Microsoft 账户信息不在本地 SAM 中，无法用 NetUserGetInfo 查询。
        return {"status": "unavailable"}
    server: str | None = None
    if domain.lower() not in (computer.lower(), ""):
        server = domain

    buffer = ctypes.c_void_p()
    code = _netapi32.NetUserGetInfo(server, user_name, 1, ctypes.byref(buffer))
    if code != NERR_SUCCESS:
        if code in (NERR_USER_NOT_FOUND, NERR_BAD_USERNAME):
            return {"status": "notFound"}
        return {"status": "unavailable"}
    try:
        info = ctypes.cast(buffer, ctypes.POINTER(_UserInfo1)).contents
        flags = int(info.usri1_flags)
        password_age = int(info.usri1_password_age)
    finally:
        _netapi32.NetApiBufferFree(buffer)

    state: dict[str, Any] = {
        "status": "ok",
        "disabled": bool(flags & UF_ACCOUNTDISABLE),
        "locked": bool(flags & UF_LOCKOUT),
        "smartcardRequired": bool(flags & UF_SMARTCARD_REQUIRED),
        "passwordExpired": False,
        "passwordDaysLeft": None,
    }
    if flags & UF_DONT_EXPIRE_PASSWD:
        return state

    modals_buffer = ctypes.c_void_p()
    modals_code = _netapi32.NetUserModalsGet(server, 0, ctypes.byref(modals_buffer))
    if modals_code != NERR_SUCCESS:
        return state
    try:
        modals = ctypes.cast(modals_buffer, ctypes.POINTER(_UserModalsInfo0)).contents
        max_age = int(modals.usrmod0_max_passwd_age)
    finally:
        _netapi32.NetApiBufferFree(modals_buffer)
    if max_age == TIMEQ_FOREVER or max_age <= 0:
        return state
    remaining = max_age - password_age
    if remaining <= 0:
        state["passwordExpired"] = True
        state["passwordDaysLeft"] = 0
    else:
        state["passwordDaysLeft"] = (remaining + 86399) // 86400
    return state


def _exe_path() -> Path | None:
    """优先使用包内附带的 AutoLogon.exe，便于随插件一起分发。"""
    try:
        from importlib.resources import files

        candidate = Path(str(files("autologon_tool").joinpath("bin/AutoLogon.exe")))
        if candidate.is_file():
            return candidate
    except Exception:
        pass
    candidate = Path(__file__).resolve().parent / "bin" / "AutoLogon.exe"
    return candidate if candidate.is_file() else None


def _helper_path() -> Path | None:
    """定位随包附带的提权助手脚本。"""
    candidate = Path(__file__).resolve().parent / "apply_helper.py"
    return candidate if candidate.is_file() else None


def _run_elevated_helper(payload: dict[str, Any]) -> dict[str, Any]:
    """把设置写入临时 JSON，经 UAC 提权运行 helper，并读取结果。"""
    helper = _helper_path()
    if helper is None:
        return {"ok": False, "message": "插件缺少 apply_helper.py，请重新安装插件"}

    python = Path(sys.executable)
    pythonw = python.with_name("pythonw.exe")
    if pythonw.is_file():
        python = pythonw

    temp_dir = Path(tempfile.mkdtemp(prefix="autologon_tool_"))
    payload_path = temp_dir / "payload.json"
    result_path = temp_dir / "result.json"
    try:
        payload_path.write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8"
        )
        info = _ShellExecuteInfo()
        info.cbSize = ctypes.sizeof(info)
        info.fMask = SEE_MASK_NOCLOSEPROCESS
        info.lpVerb = "runas"
        info.lpFile = str(python)
        info.lpParameters = f'"{helper}" "{payload_path}" "{result_path}"'
        info.lpDirectory = str(helper.parent)
        info.nShow = SW_HIDE
        if not _shell32.ShellExecuteExW(ctypes.byref(info)):
            code = ctypes.get_last_error()
            if code == ERROR_CANCELLED:
                return {
                    "ok": False,
                    "cancelled": True,
                    "message": "已取消管理员授权，设置未应用",
                }
            return {"ok": False, "message": f"无法启动提权助手（错误 {code}）"}

        exit_code = wintypes.DWORD(1)
        try:
            wait = _kernel32.WaitForSingleObject(info.hProcess, 180000)
            if wait == WAIT_TIMEOUT:
                return {"ok": False, "message": "等待管理员授权超时，设置未应用"}
            _kernel32.GetExitCodeProcess(info.hProcess, ctypes.byref(exit_code))
        finally:
            _kernel32.CloseHandle(info.hProcess)

        if not result_path.is_file():
            return {
                "ok": False,
                "message": f"提权助手未返回结果（退出码 {exit_code.value}）",
            }
        return json.loads(result_path.read_text(encoding="utf-8"))
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


_secur32 = ctypes.WinDLL("secur32", use_last_error=True)
_secur32.GetUserNameExW.argtypes = [
    ctypes.c_int,
    wintypes.LPWSTR,
    ctypes.POINTER(wintypes.ULONG),
]
_secur32.GetUserNameExW.restype = wintypes.BOOLEAN

_NAME_SAM_COMPATIBLE = 2


def _current_account() -> tuple[str, str]:
    """读取当前 Windows 登录账户，返回 (用户名, 域)。

    NameSamCompatible 会给出 ``DOMAIN\\user``；本地账户的域就是计算机名。
    微软账户通常返回 ``MicrosoftAccount\\邮箱``。取不到时回退到环境变量。
    """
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


def _status_payload() -> dict[str, Any]:
    """组装状态接口的 data 字段；密码明文永不离开 LSA。"""
    values, error = _read_winlogon()
    enabled = str(values.get("AutoAdminLogon", "")).strip() == "1"
    secret = _read_lsa_secret()
    exe = _exe_path()
    current_user, current_domain = _current_account()
    return {
        "enabled": enabled,
        "userName": str(values.get("DefaultUserName", "") or ""),
        "domain": str(values.get("DefaultDomainName", "") or ""),
        "currentUserName": current_user,
        "currentDomain": current_domain,
        "secretSaved": secret,
        "legacyPassword": bool(values.get("DefaultPassword")),
        "exePath": str(exe) if exe else "",
        "exeExists": bool(exe),
        "error": error,
    }


def _account_pair(user_name: str, domain: str) -> tuple[str, str] | None:
    """返回小写归一化的 (用户名, 域)，用于比较账户是否一致；格式无效返回 None。"""
    try:
        user, dom = _normalize_account(user_name, domain)
    except ValueError:
        return None
    return user.lower(), dom.lower()


def _with_active_flag(
    profiles: list[dict[str, str]],
    *,
    enabled: bool,
    user_name: str,
    domain: str,
) -> list[dict[str, Any]]:
    """给档案列表附加 active 标记：与当前 Winlogon 配置一致且已启用自动登录。"""
    current = _account_pair(user_name, domain)
    result: list[dict[str, Any]] = []
    for profile in profiles:
        item: dict[str, Any] = dict(profile)
        item["active"] = bool(
            enabled
            and current is not None
            and _account_pair(profile["userName"], profile["domain"]) == current
        )
        result.append(item)
    return result


def _credential_item(credential: dict[str, Any]) -> dict[str, Any]:
    """把提权助手返回的凭据校验状态转换为校验条目。"""
    status = str(credential.get("status") or "unknown")
    mapping: dict[str, tuple[str, str]] = {
        "ok": ("ok", "ok"),
        "invalidPassword": ("error", "invalidPassword"),
        "accountDisabled": ("error", "accountDisabled"),
        "accountLocked": ("error", "accountLocked"),
        "passwordExpired": ("error", "passwordExpired"),
        "mustChangePassword": ("warn", "mustChangePassword"),
        "accountExpired": ("error", "accountExpired"),
        "restricted": ("warn", "restricted"),
        "logonTypeDenied": ("error", "logonTypeDenied"),
        "invalidUser": ("error", "invalidUser"),
        "noSecret": ("error", "noSecret"),
        "noUser": ("info", "noUser"),
    }
    level, code = mapping.get(status, ("warn", "unknown"))
    params: dict[str, Any] = {}
    if code == "unknown":
        try:
            params["code"] = int(credential.get("win32Error") or 0)
        except (TypeError, ValueError):
            params["code"] = 0
    return {"key": "credential", "level": level, "code": code, "params": params}


def _diagnose_payload() -> dict[str, Any]:
    """执行登录校验：Winlogon 配置、账户状态、LSA 密钥与一次登录验证。"""
    values, error = _read_winlogon()
    extras = _read_winlogon_extras()
    items: list[dict[str, Any]] = []

    def add(key: str, level: str, code: str | None = None, **params: Any) -> None:
        items.append(
            {"key": key, "level": level, "code": code or level, "params": params}
        )

    if error:
        add("winlogonReadFailed", "error", error=error)

    enabled = str(values.get("AutoAdminLogon", "")).strip() == "1"
    user_name = str(values.get("DefaultUserName", "") or "").strip()
    domain = str(values.get("DefaultDomainName", "") or "").strip()

    add("autoAdminLogon", "ok" if enabled else "error")
    add("defaultUserName", "ok" if user_name else "error", user=user_name)
    add("defaultDomain", "ok" if domain else "warn", domain=domain)
    add("legacyPassword", "warn" if bool(values.get("DefaultPassword")) else "ok")
    count = extras.get("autoLogonCount")
    if count is not None:
        add("autoLogonCount", "warn", count=count)
    if extras.get("passwordLess"):
        add("passwordLess", "warn", value=extras.get("passwordLessValue", 0))

    if user_name:
        state = _account_state(user_name, domain)
        status = state.get("status")
        if status == "notFound":
            add("accountNotFound", "error")
        elif status == "unavailable":
            add("accountUnavailable", "info")
        else:
            issue = False
            if state.get("disabled"):
                add("accountDisabled", "error")
                issue = True
            if state.get("locked"):
                add("accountLocked", "error")
                issue = True
            if state.get("smartcardRequired"):
                add("accountSmartcard", "error")
                issue = True
            if state.get("passwordExpired"):
                add("passwordExpired", "error")
                issue = True
            elif (
                isinstance(state.get("passwordDaysLeft"), int)
                and state["passwordDaysLeft"] <= 7
            ):
                add("passwordExpiring", "warn", days=state["passwordDaysLeft"])
            if not issue:
                add("accountState", "ok")

    # 普通权限读一次 LSA 密钥，提权失败或被取消时作为兜底结果。
    secret = _read_lsa_secret()

    def add_secret_fallback() -> None:
        if secret is True:
            add("lsaSecret", "ok", "present")
        elif secret is False:
            add("lsaSecret", "error", "missing")
        else:
            add("lsaSecret", "info", "unknown")

    elevated = _run_elevated_helper({"action": "diagnose"})
    if elevated.get("ok") and isinstance(elevated.get("data"), dict):
        data = elevated["data"]
        secret_present = data.get("secretPresent")
        if secret_present is True:
            add("lsaSecret", "ok", "present")
        elif secret_present is False:
            add("lsaSecret", "error", "missing")
        else:
            add("lsaSecret", "info", "unknown")
        credential = data.get("credential")
        if isinstance(credential, dict):
            items.append(_credential_item(credential))
    elif elevated.get("cancelled"):
        add_secret_fallback()
        add("credential", "warn", "cancelled")
    else:
        add_secret_fallback()
        add("credential", "warn", "failed", message=str(elevated.get("message") or ""))

    return {"items": items}


async def _read_json_object(request: Any) -> dict[str, Any] | None:
    """读取请求体 JSON 对象；格式不对时返回 None。"""
    try:
        body = await request.json()
    except Exception:
        return None
    return body if isinstance(body, dict) else None


def _verify_settings_request(request: Any, plugin: "AutologonToolPlugin") -> bool:
    """校验写请求来自当前插件的 settings 页面，避免任意本地进程改系统自动登录。"""
    from auto_mas_core import Plugin as HostPlugin

    frontend = HostPlugin.mounted_frontend(plugin.record)
    if frontend is None:
        return False
    return (
        request.headers.get("x-plugin-ui-provider") == plugin.plugin_name
        and request.headers.get("x-plugin-ui-activation") == frontend.activation_id
        and request.headers.get("x-plugin-ui-page") == "settings"
    )


class SettingHintFields(ConfigGroup):
    """设置入口的占位分组。

    真正的账户、域和密码在本插件的自定义设置页中填写，不进入插件配置。
    这里保留一个只读提示，让宿主的声明式设置入口也能识别到本插件有设置页。
    """

    Hint: Annotated[str, ui(visibility=UiVisibility.DISABLE)] = Field(
        default="Windows 自动登录的账户与密码请在插件设置页的自定义面板中填写。",
        description="设置说明",
    )


class ProfileFields(ConfigGroup):
    """多账户档案的持久化容器。

    档案只保存「名称 / 用户名 / 域」，密码不随档案保存，仍只写入本机 LSA。
    该分组仅供插件后端读写，在宿主声明式设置页中隐藏。
    """

    Items: Annotated[JsonListString, ui(visibility=UiVisibility.HIDE)] = Field(
        default="[]",
        description="已保存的账户档案列表（JSON 数组）",
    )


class AutologonConfig(PluginConfig):
    """插件自有配置：设置入口说明与多账户档案，账户密码仍写入 Windows LSA。"""

    Status: SettingHintFields = Field(
        default_factory=SettingHintFields,
        description="设置说明",
    )
    Profiles: Annotated[ProfileFields, ui(visibility=UiVisibility.HIDE)] = Field(
        default_factory=ProfileFields,
        description="多账户档案",
    )


AutologonConfig.model_rebuild()


class AutologonToolPlugin(BasePlugin):
    """AUTO-MAS 工具页 + 设置页插件：状态面板、账户设置、登录校验与独立设置工具。"""

    config_class = AutologonConfig

    def _profiles(self) -> list[dict[str, str]]:
        """读取插件配置中保存的账户档案；损坏条目直接忽略。"""
        config = getattr(self, "config", None)
        group = getattr(config, "Profiles", None) if config is not None else None
        raw = str(getattr(group, "Items", "") or "") if group is not None else ""
        try:
            data = json.loads(raw) if raw else []
        except ValueError:
            data = []
        profiles: list[dict[str, str]] = []
        if isinstance(data, list):
            for item in data:
                if not isinstance(item, dict):
                    continue
                profile_id = str(item.get("id") or "").strip()
                name = str(item.get("name") or "").strip()
                user_name = str(item.get("userName") or "").strip()
                domain = str(item.get("domain") or "").strip()
                if profile_id and name and user_name:
                    profiles.append(
                        {
                            "id": profile_id,
                            "name": name,
                            "userName": user_name,
                            "domain": domain,
                        }
                    )
        return profiles

    async def _store_profiles(self, profiles: list[dict[str, str]]) -> None:
        """把档案列表写回插件配置（宿主负责持久化到插件配置文件）。"""
        patch = AutologonConfig.model_validate(
            {"Profiles": {"Items": json.dumps(profiles, ensure_ascii=False)}}
        )
        await self.config.update(patch, check_visibility=False)

    def _profiles_view(self) -> list[dict[str, Any]]:
        """返回带 active 标记的档案列表。"""
        values, _ = _read_winlogon()
        enabled = str(values.get("AutoAdminLogon", "")).strip() == "1"
        return _with_active_flag(
            self._profiles(),
            enabled=enabled,
            user_name=str(values.get("DefaultUserName", "") or ""),
            domain=str(values.get("DefaultDomainName", "") or ""),
        )

    def _status(self) -> dict[str, Any]:
        """状态接口的完整数据：自动登录状态 + 账户档案。"""
        data = _status_payload()
        data["profiles"] = _with_active_flag(
            self._profiles(),
            enabled=data["enabled"],
            user_name=data["userName"],
            domain=data["domain"],
        )
        return data

    @plugin_route("/status")
    async def status(self) -> dict[str, Any]:
        """返回当前自动登录状态与账户档案；密码明文永不离开 LSA。"""
        return {"code": 200, "status": "success", "data": self._status()}

    @plugin_route("/apply", methods=["POST"])
    async def apply(self, request: Any) -> dict[str, Any]:
        """应用设置页提交的账户信息；需要管理员权限时经 UAC 提权。"""
        if not _verify_settings_request(request, self):
            return {"code": 403, "status": "error", "message": "无权修改自动登录设置"}

        body = await _read_json_object(request)
        if body is None:
            return {"code": 400, "status": "error", "message": "请求格式不正确"}

        enabled = bool(body.get("enabled", True))
        user_name = str(body.get("userName", "") or "").strip()
        domain = str(body.get("domain", "") or "").strip()
        password = str(body.get("password", "") or "")
        if enabled and not user_name:
            return {"code": 422, "status": "error", "message": "请输入用户名"}

        result = _run_elevated_helper(
            {
                "enabled": enabled,
                "userName": user_name,
                "domain": domain,
                "password": password,
            }
        )
        if not result.get("ok"):
            if result.get("code") == "passwordRequired":
                return {
                    "code": 422,
                    "status": "error",
                    "message": str(result.get("message") or "更换账户后需要重新输入密码"),
                    "reason": "passwordRequired",
                }
            code = 403 if result.get("cancelled") else 500
            return {
                "code": code,
                "status": "error",
                "message": str(result.get("message") or "应用设置失败"),
            }
        return {
            "code": 200,
            "status": "success",
            "message": str(result.get("message") or "设置已应用"),
            "data": self._status(),
        }

    @plugin_route("/profiles/save", methods=["POST"])
    async def save_profile(self, request: Any) -> dict[str, Any]:
        """新建或更新一个账户档案（只保存名称、用户名和域）。"""
        if not _verify_settings_request(request, self):
            return {"code": 403, "status": "error", "message": "无权修改账户档案"}

        body = await _read_json_object(request)
        if body is None:
            return {"code": 400, "status": "error", "message": "请求格式不正确"}

        profile_id = str(body.get("id", "") or "").strip()
        name = str(body.get("name", "") or "").strip()
        user_name = str(body.get("userName", "") or "").strip()
        domain = str(body.get("domain", "") or "").strip()
        if not name:
            return {"code": 422, "status": "error", "message": "请输入档案名称"}
        if len(name) > 32:
            return {"code": 422, "status": "error", "message": "档案名称不能超过 32 个字符"}
        if not user_name:
            return {"code": 422, "status": "error", "message": "请输入用户名"}

        slash = user_name.find("\\")
        if 0 < slash < len(user_name) - 1:
            if not domain:
                domain = user_name[:slash].strip()
            user_name = user_name[slash + 1 :].strip()
        if not user_name:
            return {"code": 422, "status": "error", "message": "请输入用户名"}

        profiles = self._profiles()
        if profile_id:
            target = next((p for p in profiles if p["id"] == profile_id), None)
            if target is None:
                return {"code": 404, "status": "error", "message": "未找到对应账户档案"}
            target.update({"name": name, "userName": user_name, "domain": domain})
            message = "账户档案已更新"
        else:
            profile_id = uuid.uuid4().hex
            profiles.append(
                {
                    "id": profile_id,
                    "name": name,
                    "userName": user_name,
                    "domain": domain,
                }
            )
            message = "账户档案已保存"
        try:
            await self._store_profiles(profiles)
        except Exception as error:
            return {
                "code": 500,
                "status": "error",
                "message": f"保存账户档案失败：{type(error).__name__}: {error}",
            }
        return {
            "code": 200,
            "status": "success",
            "message": message,
            "data": {"profiles": self._profiles_view(), "savedId": profile_id},
        }

    @plugin_route("/profiles/delete", methods=["POST"])
    async def delete_profile(self, request: Any) -> dict[str, Any]:
        """删除一个账户档案；不会改动当前系统的自动登录设置。"""
        if not _verify_settings_request(request, self):
            return {"code": 403, "status": "error", "message": "无权修改账户档案"}

        body = await _read_json_object(request)
        if body is None:
            return {"code": 400, "status": "error", "message": "请求格式不正确"}

        profile_id = str(body.get("id", "") or "").strip()
        profiles = self._profiles()
        remaining = [p for p in profiles if p["id"] != profile_id]
        if len(remaining) == len(profiles):
            return {"code": 404, "status": "error", "message": "未找到对应账户档案"}
        try:
            await self._store_profiles(remaining)
        except Exception as error:
            return {
                "code": 500,
                "status": "error",
                "message": f"删除账户档案失败：{type(error).__name__}: {error}",
            }
        return {
            "code": 200,
            "status": "success",
            "message": "账户档案已删除",
            "data": {"profiles": self._profiles_view()},
        }

    @plugin_route("/diagnose", methods=["POST"])
    async def diagnose(self, request: Any) -> dict[str, Any]:
        """登录校验：只读检查 Winlogon 配置、账户状态、LSA 密钥与密码是否正确。"""
        if not _verify_settings_request(request, self):
            return {"code": 403, "status": "error", "message": "无权执行登录校验"}
        return {
            "code": 200,
            "status": "success",
            "data": _diagnose_payload(),
        }

    @plugin_route("/open", methods=["POST"])
    async def open_tool(self) -> dict[str, Any]:
        """以管理员权限打开随包附带的 AutoLogon.exe。"""
        exe = _exe_path()
        if exe is None:
            return {
                "code": 404,
                "status": "error",
                "message": "未找到 AutoLogon.exe，请重新安装插件",
            }
        result = _shell32.ShellExecuteW(
            None, "runas", str(exe), None, str(exe.parent), 1
        )
        if not result or int(result) <= 32:
            code = ctypes.get_last_error()
            return {
                "code": 500,
                "status": "error",
                "message": f"无法启动设置工具（ShellExecute={int(result or 0)}, error={code}）",
            }
        return {
            "code": 200,
            "status": "success",
            "message": "已打开自动登录设置工具",
            "data": {"exePath": str(exe)},
        }


__all__ = ["AutologonToolPlugin"]