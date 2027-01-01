from __future__ import annotations

import asyncio
import ctypes
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import time
from ctypes import wintypes
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from auto_mas_core import (
    ConfigGroup,
    PluginConfig,
    ToolDecl,
    ToolEntry,
    ToolPlugin,
    UiVisibility,
    plugin_route,
    ui,
)
from fastapi import Response
from pydantic import Field, model_validator

from . import activity_calendar, log_snapshot, log_summary
from .catalog import build_catalog
from .host_i18n import refresh_host_i18n
from .recorder import (
    RecorderError,
    ReplayResult,
    normalize_buffer_seconds,
    normalize_fps,
)
from .recorder_control import RecorderController
from .qq_control import QQControl
from .runtime import RuntimeController, RuntimeSettings
from .service_compat import (
    OFFICIAL_OBS_REPLAY_PLUGIN,
    OBS_REPLAY_SERVICE,
    initial_provided_services,
    official_obs_replay_active,
    plugin_name_or_default,
    resolve_provided_services,
    resolve_service_registry,
    service_owner,
)
from .signflow import SignError, SignFlowBusyError, SignFlowService, SignFlowSettings
from .signflow.cleanup import assess_cleanup

logger = logging.getLogger("bettermas")

def _plugin_registry_collection() -> Any:

    try:
        from auto_mas_core import Config

        return getattr(Config, "plugin_registry", None)
    except Exception:
        return None

def _plugin_registry_records() -> tuple[Any, ...]:

    try:
        from auto_mas_core import Config

        registry = getattr(Config, "plugin_registry", None)
        return tuple(registry.values()) if registry is not None else ()
    except Exception:
        logger.warning(
            "bettermas: 读取插件注册表失败，回退到运行时服务占用检查",
            exc_info=True,
        )
        return ()

WINLOGON_KEY = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon"
POLICY_GET_PRIVATE_INFORMATION = 0x00000004
POLICY_CREATE_SECRET = 0x00000020
STATUS_OBJECT_NAME_NOT_FOUND = 0xC0000034
STATUS_ACCESS_DENIED = 0xC0000022
ERROR_CANCELLED = 1223
SEE_MASK_NOCLOSEPROCESS = 0x00000040
WAIT_TIMEOUT = 0x00000102
SW_HIDE = 0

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

def _lsa_key(name: str) -> tuple[_LsaUnicodeString, ctypes.Array]:
    buffer = ctypes.create_unicode_buffer(name)
    key = _LsaUnicodeString()
    key.Length = len(name) * ctypes.sizeof(ctypes.c_wchar)
    key.MaximumLength = key.Length + ctypes.sizeof(ctypes.c_wchar)
    key.Buffer = ctypes.cast(buffer, ctypes.c_void_p)
    return key, buffer

def _ntstatus(value: int) -> int:
    return int(value) & 0xFFFFFFFF

def _read_lsa_secret(name: str = "DefaultPassword") -> bool | None:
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

def _exe_path() -> Path | None:
    try:
        from importlib.resources import files

        candidate = Path(str(files("bettermas").joinpath("bin/BetterMas.exe")))
        if candidate.is_file():
            return candidate
    except Exception:
        pass
    candidate = Path(__file__).resolve().parent / "bin" / "BetterMas.exe"
    return candidate if candidate.is_file() else None

def _helper_path() -> Path | None:
    candidate = Path(__file__).resolve().parent / "apply_helper.py"
    return candidate if candidate.is_file() else None

def _launch_elevated_tool(exe: Path) -> tuple[int, int]:
    result = _shell32.ShellExecuteW(None, "runas", str(exe), None, str(exe.parent), 1)
    if result and int(result) > 32:
        return int(result), 0
    return int(result or 0), int(ctypes.get_last_error())

def _grant_temp_dir_access(temp_dir: Path) -> None:
    user = os.environ.get("USERNAME", "").strip()
    if not user:
        return
    domain = os.environ.get("USERDOMAIN", "").strip()
    account = f"{domain}\\{user}" if domain else user
    try:
        subprocess.run(
            ["icacls", str(temp_dir), "/grant", f"{account}:(OI)(CI)F"],
            capture_output=True,
            timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        pass

_ELEVATED_HELPER_LOCK: tuple[asyncio.AbstractEventLoop, asyncio.Lock] | None = None

def _elevated_helper_lock() -> asyncio.Lock:
    global _ELEVATED_HELPER_LOCK
    loop = asyncio.get_running_loop()
    if _ELEVATED_HELPER_LOCK is None or _ELEVATED_HELPER_LOCK[0] is not loop:
        _ELEVATED_HELPER_LOCK = (loop, asyncio.Lock())
    return _ELEVATED_HELPER_LOCK[1]

async def _run_elevated_helper_async(payload: dict[str, Any]) -> dict[str, Any]:
    async with _elevated_helper_lock():
        return await asyncio.to_thread(_run_elevated_helper, payload)

def _run_elevated_helper(payload: dict[str, Any]) -> dict[str, Any]:
    helper = _helper_path()
    if helper is None:
        return {"ok": False, "message": "插件缺少 apply_helper.py，请重新安装插件"}

    python = Path(sys.executable)
    pythonw = python.with_name("pythonw.exe")
    if pythonw.is_file():
        python = pythonw

    temp_dir = Path(tempfile.mkdtemp(prefix="bettermas_"))
    _grant_temp_dir_access(temp_dir)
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

        last_error: Exception | None = None
        for _ in range(40):
            if result_path.is_file():
                try:
                    return json.loads(result_path.read_text(encoding="utf-8"))
                except PermissionError as error:
                    last_error = error
            time.sleep(0.05)
        if last_error is not None:
            return {"ok": False, "message": f"读取提权结果失败：{last_error}"}
        return {
            "ok": False,
            "message": f"提权助手未返回结果（退出码 {exit_code.value}）",
        }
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

def _plugin_version() -> str:
    try:
        from importlib.metadata import version

        return version("AutoMas-BetterMas")
    except Exception:
        pass
    try:
        import tomllib

        for parent in Path(__file__).resolve().parents:
            candidate = parent / "pyproject.toml"
            if not candidate.is_file():
                continue
            data = tomllib.loads(candidate.read_text(encoding="utf-8"))
            project = data.get("project") or {}
            if project.get("name") == "AutoMas-BetterMas":
                return str(project.get("version") or "")
    except Exception:
        pass
    return ""

def _status_payload() -> dict[str, Any]:
    values, error = _read_winlogon()
    enabled = str(values.get("AutoAdminLogon", "")).strip() == "1"
    secret = _read_lsa_secret()
    exe = _exe_path()
    current_user, current_domain = _current_account()
    return {
        "version": _plugin_version(),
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

async def _read_json_object(request: Any) -> dict[str, Any] | None:
    try:
        body = await request.json()
    except Exception:
        return None
    return body if isinstance(body, dict) else None

def _verify_settings_request(request: Any, plugin: "BetterMasPlugin") -> bool:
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

    Hint: Annotated[str, ui(visibility=UiVisibility.DISABLE)] = Field(
        default="Windows 自动登录的账户与密码请在插件设置页的自定义面板中填写。",
        description="设置说明",
    )

class ResolutionFields(ConfigGroup):

    FixedLaunch: bool = Field(
        default=False,
        description="任务开始时按「脚本 → 游戏进程」规则固定游戏分辨率",
    )
    GameResolutions: str = Field(
        default="",
        description="每行一条：脚本 -> 游戏进程 = 宽x高 [窗口|无边框|全屏]；分辨率用固定选项，推荐值随脚本自动带出，游戏进程可留空",
    )
    RestoreAfterTask: bool = Field(
        default=True,
        description="任务结束后恢复运行前的游戏窗口尺寸与 Unity 分辨率记录",
    )

class InputMethodFields(ConfigGroup):

    Enabled: bool = Field(
        default=False,
        description="输入法固定总开关：任务运行期间启用输入法护航",
    )
    LockEnglish: bool = Field(
        default=False,
        description="任务运行期间把输入法固定为英语（美国）键盘",
    )
    RestoreAfterTask: bool = Field(
        default=True,
        description="任务结束后还原任务开始前的输入法",
    )

    @model_validator(mode="before")
    @classmethod
    def _migrate_enabled(cls, data: Any) -> Any:
        if isinstance(data, dict) and "Enabled" not in data:
            return {**data, "Enabled": bool(data.get("LockEnglish", False))}
        return data

class LogSummaryFields(ConfigGroup):

    Enabled: bool = Field(
        default=True,
        description="启用日志汇总：任务结束后自动读取各软件日志并收集材料",
    )
    AutoAfterTask: bool = Field(
        default=True,
        description="任务结束后自动读取一次日志",
    )
    Days: int = Field(
        default=log_summary.DEFAULT_DAYS,
        ge=1,
        le=log_summary.MAX_DAYS,
        description="读取最近几天的日志",
    )
    AttachToNotification: bool = Field(
        default=False,
        description="随通知附送：按游戏生成材料汇总图并通过 AUTO-MAS 通知发送",
    )

class ActivityCalendarFields(ConfigGroup):

    Enabled: bool = Field(
        default=False,
        description="活动日历总开关：控制面板使用与随通知附送活动提醒；不影响启动后自动同步",
    )
    AutoSync: bool = Field(
        default=True,
        description="启动后自动同步：使用活动日历功能时在 AUTO-MAS 启动后自动同步一次；30 分钟内不重复更新",
    )
    AttachToNotification: bool = Field(
        default=False,
        description="随通知附送：任务结束时附带未来 7 天活动开始 / 结束提醒（受总开关约束）",
    )
    Games: str = Field(
        default="",
        description="同步活动的游戏（英文逗号分隔的游戏标识，如 ys,sr）",
    )
    IntervalHours: int = Field(
        default=activity_calendar.DEFAULT_INTERVAL_HOURS,
        ge=activity_calendar.MIN_INTERVAL_HOURS,
        le=activity_calendar.MAX_INTERVAL_HOURS,
        description="旧版活动同步间隔（兼容保留，已改为启动后自动同步）",
    )

class SignFlowFields(ConfigGroup):

    Enabled: bool = Field(
        default=False,
        description="启用内置签到（signflow）：通过下方触发开关或手动按钮执行签到",
    )
    AutoOnStartup: bool = Field(
        default=True,
        description="启动 AUTO-MAS 时自动签到一次（与运行时自动签到互斥，开启后另一项会自动关闭）",
    )
    AutoOnScriptRun: bool = Field(
        default=False,
        description="脚本运行时自动签到一次（与启动时自动签到互斥，开启后另一项会自动关闭）",
    )

    @model_validator(mode="before")
    @classmethod
    def _exclusive_auto_triggers(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        startup = bool(data.get("AutoOnStartup", True))
        script = bool(data.get("AutoOnScriptRun", False))
        if startup and script:
            return {**data, "AutoOnScriptRun": False}
        return data

    MaxAttempts: int = Field(
        default=3,
        ge=1,
        le=10,
        description="兼容旧配置保留；最大尝试次数固定为 3 次（隐藏项）",
    )
    MiyousheCoin: bool = Field(
        default=False,
        description="米游币讨论区签到开关：开启可能触发米游社人机验证 / 风控，需确认风险后再启用",
    )
    KuroCoin: bool = Field(
        default=False,
        description="库洛币任务开关：开启会在库街区执行浏览/点赞/分享等社区任务，可能触发风控，需确认风险后再启用",
    )
    TaygedoCoin: bool = Field(
        default=False,
        description="塔塔币任务开关：开启会在塔吉多执行浏览/点赞/分享等社区任务，可能触发风控，需确认风险后再启用",
    )
    Notify: bool = Field(
        default=True,
        description="随通知附送：签到结束后通过 AUTO-MAS 通知渠道通告签到结果",
    )
    CaptchaAuto: bool = Field(
        default=True,
        description="发送登录验证码遇到极验人机验证时，自动识别并重试发送（图标点选题使用内置本地模型离线识别）；失败会自动回退为手动验证",
    )
    AutoRefreshCredentials: bool = Field(
        default=True,
        description="每次签到前自动尝试刷新可续期的凭据（森空岛、米游社、塔吉多）；12 小时内不重复刷新，失败后自动退避，不会连续重试",
    )

class RecorderFields(ConfigGroup):

    Enabled: bool = Field(
        default=False,
        description="启用失败录屏：后台持续录制最近一段画面，任务失败时保存回放",
    )
    CaptureMode: Literal["fullscreen", "window"] = Field(
        default="fullscreen",
        description="录制范围：fullscreen 全屏，window 仅录制游戏/模拟器窗口（未找到时回退全屏）",
    )
    Resolution: Literal["original", "1440p", "1080p", "720p", "480p"] = Field(
        default="original",
        description="录制分辨率（原始分辨率或按高度等比缩放）",
    )
    Fps: Literal[30, 60, 90, 120] = Field(
        default=30,
        description="录制帧率（30/60/90/120，每 30 一档；旧配置的 15/24 帧自动回退到 30 帧）",
    )

    @model_validator(mode="before")
    @classmethod
    def _migrate_legacy_options(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        migrated = dict(data)
        if "Fps" in migrated:
            migrated["Fps"] = normalize_fps(migrated.get("Fps"))
        if "BufferSeconds" in migrated:
            migrated["BufferSeconds"] = normalize_buffer_seconds(
                migrated.get("BufferSeconds")
            )
        return migrated

    BufferSeconds: int = Field(
        default=60,
        ge=60,
        le=600,
        description="回放缓冲时长（秒，仅支持 1/3/5/10 分钟档位，即 60/180/300/600；旧档位自动就近迁移）",
    )
    AutoSnapshotOnLogError: bool = Field(
        default=True,
        description="日志报错自动快照：脚本日志出现报错行时自动保存最近录屏快照（不归档到任务历史）",
    )
    SegmentSeconds: int = Field(
        default=8,
        ge=3,
        le=30,
        description="分段录制时长（秒）",
    )
    ShowCursor: bool = Field(
        default=True,
        description="录制鼠标指针",
    )
    RecordSystemAudio: bool = Field(
        default=False,
        description="录制程序声音：同时录制系统播放的声音（游戏/程序音频）",
    )
    HardwareEncoding: bool = Field(
        default=True,
        description="允许硬件编码",
    )
    AttachToNotification: bool = Field(
        default=False,
        description="随通知附送：保存失败回放后，通过 AUTO-MAS 通知渠道发送回放信息",
    )
    SaveDir: str = Field(
        default="",
        description="回放保存位置：留空使用插件数据目录，支持绝对路径与环境变量",
    )
    AutoCleanMode: Literal["off", "time", "size"] = Field(
        default="off",
        description="自动清理视频缓存模式：off 关闭，time 按保留天数，size 按总容量 GB",
    )
    AutoCleanDays: int = Field(
        default=0,
        ge=0,
        le=30,
        description="自动清理时间模式的保留天数；0 表示跟随日志汇总天数，1-30 为单独指定天数",
    )
    AutoCleanSizeGB: float = Field(
        default=5.0,
        ge=0.1,
        le=500.0,
        description="视频缓存容量上限（GB）；超过后自动删除最老的录像文件",
    )

class QQBotFields(ConfigGroup):

    Enabled: bool = Field(
        default=False,
        description="QQ 机器人控制总开关（默认关闭）；开启后接管本插件扩展的私聊指令，"
        "关闭后解除挂接、移除 QQ 指令面板并恢复宿主原生命令",
    )
    TaskControl: bool = Field(
        default=False,
        description="允许绑定管理员在 QQ 私聊使用任务启停快捷指令："
        "重试托管、启动队列、停止任务；关闭时宿主原生的 /重试、/启动队列 仍交回宿主处理",
    )
    PluginManage: bool = Field(
        default=False,
        description="允许绑定管理员在 QQ 私聊使用插件管理快捷指令："
        "启用插件、禁用插件、重载插件",
    )
    HighRisk: bool = Field(
        default=False,
        description="允许绑定管理员在 QQ 私聊使用高危操作快捷指令："
        "停止全部任务、卸载插件；界面开启前会弹出警示确认",
    )

class BetterMasConfig(PluginConfig):

    Status: SettingHintFields = Field(
        default_factory=SettingHintFields,
        description="设置说明",
    )
    Resolution: ResolutionFields = Field(
        default_factory=ResolutionFields,
        description="启动分辨率固定",
    )
    InputMethod: InputMethodFields = Field(
        default_factory=InputMethodFields,
        description="输入法固定",
    )
    LogSummary: LogSummaryFields = Field(
        default_factory=LogSummaryFields,
        description="日志汇总",
    )
    ActivityCalendar: ActivityCalendarFields = Field(
        default_factory=ActivityCalendarFields,
        description="活动日历",
    )
    SignFlow: SignFlowFields = Field(
        default_factory=SignFlowFields,
        description="内置签到（signflow）",
    )
    Recorder: RecorderFields = Field(
        default_factory=RecorderFields,
        description="内置失败录屏",
    )
    QQBot: QQBotFields = Field(
        default_factory=QQBotFields,
        description="QQ 机器人控制",
    )

BetterMasConfig.model_rebuild()

class BetterMasTool(ToolEntry):
    pass

class BetterMasPlugin(ToolPlugin):

    config_class = BetterMasConfig
    tool_type_key = "bettermas"
    decl = ToolDecl(tool_class=BetterMasTool)
    provides_services = {
        "signflow.skland.roles": "skland_roles",
        "signflow.skland.progression": "skland_progression",
        "obs.save_replay": "save_replay",
    }

    def __init__(self, config: Any = None, record: Any = None) -> None:
        super().__init__(config=config, record=record)
        self._runtime: RuntimeController | None = None
        self._recorder: RecorderController | None = None
        self._owns_replay_service = True
        self._replay_service_standby_key = ""
        self._replay_service_registry: Any = None
        self._obs_state_signal_cls: Any = None
        self._obs_state_receiver: Any = None
        self._registry_collection: Any = None
        self._registry_receiver: Any = None
        self._service_changed_signal: Any = None
        self._service_changed_receiver: Any = None
        self._refreshing_replay_ownership = False
        self._activity_task: asyncio.Task[None] | None = None
        self._activity_lock = asyncio.Lock()
        self._activity_startup_sync_done = False
        self._signflow: SignFlowService | None = None
        self._arknights_service: Any = None
        self._signflow_task: asyncio.Task[None] | None = None
        self._signflow_qr: Any = None
        self._signflow_sms: Any = None
        self._signflow_trigger_lock: asyncio.Lock | None = None
        self._signflow_bg_tasks: set[asyncio.Task[Any]] = set()
        self._runtime_signflow_pending = False
        self._signflow_cleanup_task: asyncio.Task[Any] | None = None
        self._qq_control: QQControl | None = None

    async def on_enable(self) -> None:
        # 热重载后宿主词表快照仍停留在旧版本，新增词条会回退英文或露出裸 key；
        # 启用时主动让宿主重算一次快照并广播 i18n.updated，前端无需手动刷新。
        try:
            await refresh_host_i18n()
        except Exception:
            logger.debug("bettermas: 刷新宿主词表快照失败", exc_info=True)
        records = _plugin_registry_records()
        declared = initial_provided_services(_DECLARED_SERVICES, records)
        resolved = resolve_provided_services(
            declared,
            getattr(self, "services", None),
            records,
            plugin_name=plugin_name_or_default(self),
        )
        self.provides_services = resolved
        type(self).provides_services = dict(resolved)
        self._replay_service_registry = resolve_service_registry(
            getattr(self, "services", None)
        )
        self._owns_replay_service = OBS_REPLAY_SERVICE in resolved
        if self._owns_replay_service:
            self._replay_service_standby_key = ""
        elif official_obs_replay_active(records):
            self._replay_service_standby_key = "officialObsReplay"
        else:
            self._replay_service_standby_key = "legacyRecorder"
        try:
            runtime = self._get_runtime()
            runtime.attach()
            skip_input = runtime.has_attach_conflict() and not runtime.is_attached()
            if skip_input:
                logger.warning(
                    "bettermas: 任务入口已被其他插件接管，跳过输入法恢复以免干扰接管插件"
                )
            await asyncio.to_thread(runtime.recover, include_input=not skip_input)
        except Exception:
            logger.exception("bettermas: 启动任务期护航失败（自动登录功能不受影响）")
        self._activity_startup_sync_done = False
        self._start_activity_loop()
        try:
            startup = await asyncio.to_thread(self._get_signflow().startup_sync)
            if startup.get("source") or startup.get("imported") or startup.get("recovered"):
                logger.info("bettermas: signflow 启动同步：%s", startup)
        except Exception:
            logger.exception("bettermas: signflow 启动同步失败")
        self._start_signflow_loop()
        self._schedule_signflow_trigger("startup")
        self._recorder_controller().start()
        self._install_log_snapshot_watcher()
        self._connect_replay_watchers()
        self._start_qq_control()

    async def on_disable(self) -> None:
        self._disconnect_replay_watchers()
        tasks = list(self._signflow_bg_tasks)
        self._signflow_bg_tasks.clear()
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._runtime_signflow_pending = False
        self._signflow_cleanup_task = None
        await self._stop_signflow_loop()
        self._stop_activity_loop()
        if self._recorder is not None:
            try:
                await self._recorder.stop()
            except Exception:
                logger.exception("bettermas: 停止失败录屏失败")
        self._detach_log_snapshot_watcher()
        await self._stop_qq_control(remove_panel=True)
        if self._runtime is not None:
            try:
                await asyncio.to_thread(self._runtime.detach)
            except Exception:
                logger.exception("bettermas: 停用任务期护航失败")

    async def on_teardown(self) -> None:
        await self._stop_qq_control()
        self._disconnect_replay_watchers()
        if self._recorder is not None:
            try:
                await self._recorder.stop()
            except Exception:
                logger.exception("bettermas: 退出时停止失败录屏失败")
        self._detach_log_snapshot_watcher()

    async def on_fail_cleanup(
        self, during: Any = None, lifecycle_context: Any = None, exc: Any = None
    ) -> None:
        await self._stop_qq_control()
        self._disconnect_replay_watchers()
        if self._recorder is not None:
            try:
                await self._recorder.stop()
            except Exception:
                logger.exception("bettermas: 生命周期失败清理录屏异常")
        self._detach_log_snapshot_watcher()

    def _disconnect_replay_watchers(self) -> None:
        signal_cls = self._obs_state_signal_cls
        receiver = self._obs_state_receiver
        if signal_cls is not None and receiver is not None:
            try:
                signal_cls.disconnect(
                    receiver, phase="runtime", kind="set", field="state"
                )
            except Exception:  # noqa: BLE001
                logger.debug("bettermas: 断开 OBS 插件状态监听失败", exc_info=True)
        self._obs_state_signal_cls = None
        self._obs_state_receiver = None
        collection = self._registry_collection
        registry_receiver = self._registry_receiver
        if collection is not None and registry_receiver is not None:
            for kind in ("add", "remove"):
                try:
                    collection.disconnect(
                        registry_receiver, phase="runtime", kind=kind
                    )
                except Exception:  # noqa: BLE001
                    logger.debug("bettermas: 断开插件注册表监听失败", exc_info=True)
        self._registry_collection = None
        self._registry_receiver = None
        signal = self._service_changed_signal
        host_receiver = self._service_changed_receiver
        if signal is not None and host_receiver is not None:
            try:
                signal.disconnect(host_receiver)
            except Exception:  # noqa: BLE001
                logger.debug("bettermas: 断开服务变更监听失败", exc_info=True)
        self._service_changed_signal = None
        self._service_changed_receiver = None

    def _connect_replay_watchers(self) -> None:
        self._disconnect_replay_watchers()
        records = _plugin_registry_records()
        record_cls = type(records[0]) if records else None
        connect = getattr(record_cls, "connect", None) if record_cls else None
        if callable(connect):

            def obs_record_receiver(
                sender: Any, event: Any = None, *args: Any, **kwargs: Any
            ) -> None:
                info = getattr(sender, "info", None)
                if (
                    str(getattr(info, "plugin_name", "") or "")
                    != OFFICIAL_OBS_REPLAY_PLUGIN
                ):
                    return
                self._on_obs_record_changed(sender, event)

            receiver = obs_record_receiver
            try:
                connect(receiver, phase="runtime", kind="set", field="state")
                self._obs_state_signal_cls = record_cls
                self._obs_state_receiver = receiver
            except Exception:  # noqa: BLE001
                self._obs_state_signal_cls = None
                self._obs_state_receiver = None
                logger.debug("bettermas: 订阅 OBS 插件状态失败", exc_info=True)

        collection = _plugin_registry_collection()
        collection_connect = getattr(collection, "connect", None)
        if collection is not None and callable(collection_connect):

            def registry_receiver(
                sender: Any, event: Any = None, *args: Any, **kwargs: Any
            ) -> None:
                self._on_plugin_registry_changed(event)

            registry_receiver_fn = registry_receiver
            try:
                collection_connect(registry_receiver_fn, phase="runtime", kind="add")
                collection_connect(
                    registry_receiver_fn, phase="runtime", kind="remove"
                )
                self._registry_collection = collection
                self._registry_receiver = registry_receiver_fn
            except Exception:  # noqa: BLE001
                for kind in ("add", "remove"):
                    try:
                        collection.disconnect(
                            registry_receiver_fn, phase="runtime", kind=kind
                        )
                    except Exception:  # noqa: BLE001
                        pass
                self._registry_collection = None
                self._registry_receiver = None
                logger.debug("bettermas: 订阅插件注册表变化失败", exc_info=True)

        try:
            from app.plugin.signals import service_changed

            receiver = self._on_host_service_changed
            self._service_changed_signal = service_changed
            self._service_changed_receiver = receiver
            service_changed.connect(receiver, weak=False)
        except Exception:  # noqa: BLE001
            self._service_changed_signal = None
            self._service_changed_receiver = None
            logger.debug("bettermas: 订阅宿主服务变更失败", exc_info=True)

    def _on_plugin_registry_changed(self, event: Any = None) -> None:
        kind = str(getattr(event, "kind", "") or "")
        if kind in {"add", "remove"}:
            self._refresh_replay_service_ownership()

    def _on_obs_record_changed(
        self, sender: Any, event: Any = None, *args: Any, **kwargs: Any
    ) -> None:
        field = str(getattr(event, "field", "") or "")
        if field not in {"state", "enabled"}:
            return
        state_override = (
            getattr(event, "value", None) if field == "state" else None
        )
        self._refresh_replay_service_ownership(obs_state_override=state_override)

    def _on_host_service_changed(
        self,
        sender: Any,
        name: Any = None,
        action: Any = None,
        owner: Any = None,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        if str(name or "") != OBS_REPLAY_SERVICE:
            return
        self._refresh_replay_service_ownership()

    def _refresh_replay_service_ownership(
        self, *, obs_state_override: Any = None
    ) -> None:
        if self._refreshing_replay_ownership:
            return
        self._refreshing_replay_ownership = True
        try:
            records = _plugin_registry_records()
            plugin_name = plugin_name_or_default(self)
            active = official_obs_replay_active(
                records, state_override=obs_state_override
            )
            declared = initial_provided_services(
                _DECLARED_SERVICES,
                records,
                obs_active_override=active,
            )
            services = getattr(self, "services", None)
            resolved = resolve_provided_services(
                declared,
                services,
                records,
                plugin_name=plugin_name,
                obs_active_override=active,
            )
            wants_own = OBS_REPLAY_SERVICE in resolved
            registry = self._replay_service_registry or resolve_service_registry(
                services
            )
            self._replay_service_registry = registry
            if registry is not None:
                owner = service_owner(registry, OBS_REPLAY_SERVICE)
                if wants_own:
                    try:
                        current = registry.get(OBS_REPLAY_SERVICE)
                    except Exception:  # noqa: BLE001
                        current = None
                    if current is None:
                        try:
                            registry.register(
                                OBS_REPLAY_SERVICE,
                                self.save_replay,
                                owner=plugin_name,
                            )
                        except Exception:  # noqa: BLE001
                            logger.warning(
                                "bettermas: 动态注册 obs.save_replay 失败，暂不启动内置录屏",
                                exc_info=True,
                            )
                            wants_own = False
                    elif owner != plugin_name:
                        wants_own = False
                elif owner == plugin_name:
                    try:
                        registry.unregister(
                            OBS_REPLAY_SERVICE, owner=plugin_name
                        )
                    except Exception:  # noqa: BLE001
                        logger.warning(
                            "bettermas: 动态释放 obs.save_replay 失败",
                            exc_info=True,
                        )
            if wants_own:
                resolved[OBS_REPLAY_SERVICE] = "save_replay"
            else:
                resolved.pop(OBS_REPLAY_SERVICE, None)
            self.provides_services = resolved
            type(self).provides_services = dict(resolved)
            self._owns_replay_service = wants_own
            if wants_own:
                self._replay_service_standby_key = ""
            elif active:
                self._replay_service_standby_key = "officialObsReplay"
            else:
                self._replay_service_standby_key = "legacyRecorder"
        finally:
            self._refreshing_replay_ownership = False

    def _recorder_dir(self) -> Path:
        try:
            from auto_mas_core.execution_session import is_worker

            worker = bool(is_worker())
        except Exception:
            worker = False
        if worker:
            try:
                from auto_mas_core import Config

                candidate = Path(str(Config.work_path)) / "data" / "bettermas" / "recorder"
                candidate.mkdir(parents=True, exist_ok=True)
                probe = candidate / f".worker-probe-{os.getpid()}"
                probe.write_bytes(b"")
                probe.unlink()
                return candidate
            except Exception:
                logger.debug(
                    "bettermas: 无法写入主录屏目录，回退到执行器数据目录", exc_info=True
                )
        return self._data_dir() / "recorder"

    def _recorder_controller(self) -> RecorderController:
        if self._recorder is None:
            self._recorder = RecorderController(self, self._recorder_dir())
        return self._recorder

    def _recorder_snapshot(self) -> dict[str, Any]:
        try:
            return self._recorder_controller().snapshot()
        except Exception as exc:
            logger.exception("bettermas: 读取失败录屏状态失败")
            return {
                "enabled": bool(getattr(getattr(getattr(self, "config", None), "Recorder", None), "Enabled", False)),
                "state": "error",
                "error": str(exc),
                "messageKey": "runtimeFailed",
                "messageDetail": str(exc),
                "lastFailed": True,
                "lastPath": "",
                "lastSnapshotPath": "",
                "autoSnapshotOnLogError": True,
                "testing": False,
                "savingReplay": False,
                "resolution": "original",
                "fps": 30,
                "bufferSeconds": 60,
                "segmentSeconds": 8,
                "showCursor": True,
                "hardwareEncoding": True,
                "attachToNotification": False,
                "saveDir": "",
                "effectiveSaveDir": "",
                "saveDirError": "",
                "autoCleanMode": "off",
                "autoCleanDays": 0,
                "autoCleanSizeGB": 5.0,
                "cleanupDays": log_summary.DEFAULT_DAYS,
            }

    def _install_log_snapshot_watcher(self) -> None:
        try:
            log_snapshot.install_log_watcher()
            log_snapshot.set_log_error_sink(self._on_script_log_error_line)
        except Exception:
            logger.debug("bettermas: 安装日志报错自动快照监听失败", exc_info=True)

    def _detach_log_snapshot_watcher(self) -> None:
        try:
            log_snapshot.clear_log_error_sink(self._on_script_log_error_line)
        except Exception:
            logger.debug("bettermas: 注销日志报错自动快照监听失败", exc_info=True)

    def _on_script_log_error_line(self, line: str) -> None:
        try:
            self._recorder_controller().on_log_error_line(line)
        except Exception:
            logger.debug("bettermas: 处理日志报错自动快照触发失败", exc_info=True)

    def _get_runtime(self) -> RuntimeController:
        if self._runtime is None:
            self._runtime = RuntimeController(
                self._runtime_settings,
                self._data_dir(),
                task_started_callback=self._on_runtime_task_started,
                task_ended_callback=self._on_runtime_task_ended,
                before_power_callback=self._wait_for_signflow_cleanup,
            )
        return self._runtime

    def _on_runtime_task_started(self) -> None:

        try:
            settings = self._signflow_settings()
        except Exception:
            logger.debug("bettermas: 读取 signflow 运行时设置失败", exc_info=True)
            self._runtime_signflow_pending = False
            return
        if not settings.enabled or not settings.auto_on_script_run:
            self._runtime_signflow_pending = False
            return
        self._runtime_signflow_pending = True
        self._schedule_signflow_trigger("script")

    def _schedule_runtime_signflow_cleanup(self) -> asyncio.Task[Any] | None:

        if not self._runtime_signflow_pending:
            return self._signflow_cleanup_task
        self._runtime_signflow_pending = False
        try:
            settings = self._signflow_settings()
        except Exception:
            logger.debug("bettermas: 读取 signflow 收尾设置失败", exc_info=True)
            return None
        if not settings.enabled or not settings.auto_on_script_run:
            return None
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return None
        self._signflow_cleanup_task = self._spawn_signflow_bg(
            self._run_signflow_runtime_cleanup(), "bettermas-signflow-cleanup"
        )
        return self._signflow_cleanup_task

    def _on_runtime_task_ended(self) -> None:

        self._schedule_runtime_signflow_cleanup()

    async def _wait_for_signflow_cleanup(self) -> None:

        self._schedule_runtime_signflow_cleanup()
        task = self._signflow_cleanup_task
        if task is None or task.done():
            return
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            current = asyncio.current_task()
            if task.cancelled() and (current is None or current.cancelling() == 0):
                logger.warning("bettermas: signflow 收尾任务已取消，继续执行电源操作")
                return
            raise
        except Exception:
            logger.exception("bettermas: 等待 signflow 运行结束收尾失败")

    async def _run_signflow_runtime_cleanup(self) -> None:

        if self._signflow_trigger_lock is None:
            self._signflow_trigger_lock = asyncio.Lock()
        async with self._signflow_trigger_lock:
            service = self._get_signflow()
            await service.engine.wait_idle()
            snapshot = await service.snapshot()
            abnormal, retryable, problems = assess_cleanup(snapshot)
            if not abnormal:
                return
            triggered: list[str] = []
            if retryable:
                try:
                    triggered = await service.trigger_cleanup()
                except Exception:
                    logger.exception("bettermas: signflow 运行结束收尾补签触发失败")
                if triggered:
                    logger.info(
                        "bettermas: signflow 运行结束收尾已补签 %s 个目标",
                        len(triggered),
                    )
                    service.engine.wake()
                await service.engine.wait_idle()
                snapshot = await service.snapshot()
            report_ids = sorted(set(retryable) | set(problems) | set(triggered))
            if report_ids:
                await self._notify_signflow_round(report_ids)

    def _runtime_settings(self) -> RuntimeSettings:
        cfg = getattr(self, "config", None)
        resolution = getattr(cfg, "Resolution", None)
        input_method = getattr(cfg, "InputMethod", None)
        log_summary_cfg = getattr(cfg, "LogSummary", None)
        activity_cfg = getattr(cfg, "ActivityCalendar", None)
        return RuntimeSettings(
            fixed_resolution_enabled=bool(getattr(resolution, "FixedLaunch", False)),
            game_resolutions=str(getattr(resolution, "GameResolutions", "") or ""),
            restore_resolution_after_task=bool(
                getattr(resolution, "RestoreAfterTask", True)
            ),
            ime_enabled=bool(
                getattr(input_method, "Enabled", getattr(input_method, "LockEnglish", False))
            ),
            ime_lock_english=bool(getattr(input_method, "LockEnglish", False)),
            ime_restore_after_task=bool(
                getattr(input_method, "RestoreAfterTask", True)
            ),
            log_summary_enabled=bool(getattr(log_summary_cfg, "Enabled", True)),
            log_summary_auto_after_task=bool(
                getattr(log_summary_cfg, "AutoAfterTask", True)
            ),
            log_summary_days=int(
                getattr(log_summary_cfg, "Days", log_summary.DEFAULT_DAYS)
                or log_summary.DEFAULT_DAYS
            ),
            log_summary_attach_notification=bool(
                getattr(log_summary_cfg, "AttachToNotification", False)
            ),
            activity_enabled=bool(getattr(activity_cfg, "Enabled", False)),
            activity_auto_sync=bool(getattr(activity_cfg, "AutoSync", True)),
            activity_attach_notification=bool(
                getattr(activity_cfg, "AttachToNotification", False)
            ),
            activity_games=str(getattr(activity_cfg, "Games", "") or ""),
        )

    def _log_summary_settings(self) -> tuple[bool, bool, int, bool]:
        settings = self._runtime_settings()
        return (
            bool(settings.log_summary_enabled),
            bool(settings.log_summary_auto_after_task),
            log_summary._clamp_days(settings.log_summary_days),
            bool(settings.log_summary_attach_notification),
        )

    def _log_summary_payload(self) -> dict[str, Any]:
        enabled, auto_after_task, days, attach = self._log_summary_settings()
        store = log_summary.load_store(self._data_dir())
        payload = log_summary.build_payload(
            store,
            days=days,
            enabled=enabled,
            auto_after_task=auto_after_task,
            attach_to_notification=attach,
            data_dir=self._data_dir(),
        )
        if not payload["sources"]:
            try:
                sources = []
                for source in log_summary.discover_sources(days):
                    row = log_summary._source_summary(source)
                    row.update(
                        {
                            "files": len(source.get("files") or []),
                            "entries": 0,
                            "found": bool(source.get("files")),
                        }
                    )
                    sources.append(row)
                payload["sources"] = sources[: log_summary.PUBLIC_SOURCE_LIMIT]
            except Exception:
                logger.debug("bettermas: 预发现日志来源失败", exc_info=True)
        return payload

    @staticmethod
    def _data_dir() -> Path:
        try:
            from auto_mas_core import Config

            return Path(str(Config.data_path)) / "bettermas"
        except Exception:  # pragma: no cover
            logger.warning("bettermas: 读取宿主 Config.data_path 失败，改用临时目录")
            return Path(tempfile.gettempdir()) / "auto-mas-bettermas"

    def _qq_control_enabled(self) -> bool:
        group = getattr(getattr(self, "config", None), "QQBot", None)
        return bool(getattr(group, "Enabled", False))

    def _qq_control_capabilities(self) -> dict[str, bool]:
        group = getattr(getattr(self, "config", None), "QQBot", None)
        return {
            "taskControl": bool(getattr(group, "TaskControl", False)),
            "pluginManage": bool(getattr(group, "PluginManage", False)),
            "highRisk": bool(getattr(group, "HighRisk", False)),
        }

    def _get_qq_control(self) -> QQControl:
        if self._qq_control is None:
            self._qq_control = QQControl(
                enabled=self._qq_control_enabled,
                capabilities=self._qq_control_capabilities,
                state_path=self._data_dir() / "qq_panel.json",
            )
        return self._qq_control

    def _start_qq_control(self) -> None:
        try:
            from auto_mas_core.execution_session import is_worker

            if bool(is_worker()):
                return
        except Exception:  # noqa: BLE001
            pass
        try:
            self._get_qq_control().start()
        except Exception:
            logger.exception("bettermas: 启动 QQ 机器人只读查询失败")

    async def _stop_qq_control(self, *, remove_panel: bool = False) -> None:
        if self._qq_control is None:
            return
        try:
            await self._qq_control.stop(remove_panel=remove_panel)
        except Exception:
            logger.exception("bettermas: 停止 QQ 机器人只读查询失败")

    @plugin_route("/qqbot")
    async def qqbot_state(self) -> dict[str, Any]:
        return {
            "code": 200,
            "status": "success",
            "data": self._get_qq_control().snapshot(),
        }

    @plugin_route("/qqbot/refresh", methods=["POST"])
    async def qqbot_refresh(self, request: Any) -> dict[str, Any]:
        if not _verify_settings_request(request, self):
            return {"code": 403, "status": "error", "message": "无权刷新 QQ 机器人状态"}
        control = self._get_qq_control()
        try:
            await control.tick(force_panel=True)
        except Exception:
            logger.exception("bettermas: 刷新 QQ 机器人只读查询状态失败")
        return {"code": 200, "status": "success", "data": control.snapshot()}

    def _runtime_status(self) -> dict[str, Any]:
        if self._runtime is None:
            return {
                "active": False,
                "hooks": {"attached": [], "errors": []},
                "events": [],
                "config": {},
            }
        try:
            return self._runtime.snapshot()
        except Exception as exc:
            logger.exception("bettermas: 读取任务期护航状态失败")
            return {"active": False, "hooks": {"attached": [], "errors": [str(exc)]}}

    @plugin_route("/status")
    async def status(self) -> dict[str, Any]:
        data = _status_payload()
        data["runtime"] = self._runtime_status()
        return {"code": 200, "status": "success", "data": data}

    async def save_replay(self) -> ReplayResult | None:
        return await self._recorder_controller().save_replay()

    @plugin_route("/recorder")
    async def recorder_state(self) -> dict[str, Any]:
        return {
            "code": 200,
            "status": "success",
            "data": self._recorder_snapshot(),
        }

    @plugin_route("/recorder/test", methods=["POST"])
    async def recorder_test(self, request: Any) -> dict[str, Any]:
        if not _verify_settings_request(request, self):
            return {"code": 403, "status": "error", "message": "无权测试录屏"}
        controller = self._recorder_controller()
        try:
            await controller.test_recording()
        except RecorderError as exc:
            snapshot = self._recorder_snapshot()
            return {
                "code": 500,
                "status": "error",
                "message": str(exc),
                "data": snapshot,
            }
        except Exception as exc:
            logger.exception("bettermas: 测试录屏失败")
            return {
                "code": 500,
                "status": "error",
                "message": str(exc) or type(exc).__name__,
                "data": self._recorder_snapshot(),
            }
        snapshot = self._recorder_snapshot()
        return {
            "code": 200,
            "status": "success",
            "message": str(snapshot.get("lastPath") or ""),
            "data": snapshot,
        }

    @plugin_route("/recorder/open_location", methods=["POST"])
    async def recorder_open_location(self, request: Any) -> dict[str, Any]:
        if not _verify_settings_request(request, self):
            return {"code": 403, "status": "error", "message": "无权打开录屏位置"}
        controller = self._recorder_controller()
        try:
            await controller.open_location()
        except RecorderError as exc:
            return {
                "code": 400,
                "status": "error",
                "message": str(exc),
                "data": self._recorder_snapshot(),
            }
        except Exception as exc:
            logger.exception("bettermas: 打开录屏位置失败")
            return {
                "code": 500,
                "status": "error",
                "message": str(exc) or type(exc).__name__,
                "data": self._recorder_snapshot(),
            }
        return {
            "code": 200,
            "status": "success",
            "message": "已打开文件位置",
            "data": self._recorder_snapshot(),
        }

    def _settings_record_uid(self) -> str:
        try:
            record = getattr(self, "record", None)
            uid = getattr(record, "uid", None) if record is not None else None
            return str(uid) if uid else ""
        except Exception:
            return ""

    async def _overview_payload(self) -> dict[str, Any]:
        errors: list[str] = []

        def mark_failed(section: str) -> None:
            if section not in errors:
                errors.append(section)

        auto_login: dict[str, Any] = {
            "enabled": False,
            "userName": "",
            "domain": "",
            "currentUserName": "",
            "currentDomain": "",
            "secretSaved": None,
            "legacyPassword": False,
            "exeExists": True,
            "error": "",
        }
        try:
            status = await asyncio.to_thread(_status_payload)
            auto_login = {
                "enabled": bool(status.get("enabled")),
                "userName": str(status.get("userName") or ""),
                "domain": str(status.get("domain") or ""),
                "currentUserName": str(status.get("currentUserName") or ""),
                "currentDomain": str(status.get("currentDomain") or ""),
                "secretSaved": status.get("secretSaved"),
                "legacyPassword": bool(status.get("legacyPassword")),
                "exeExists": bool(status.get("exeExists")),
                "error": str(status.get("error") or ""),
            }
        except Exception as exc:
            mark_failed("autoLogin")
            logger.exception("bettermas: 读取自动登录总览失败")
            auto_login["error"] = str(exc)

        runtime_view: dict[str, Any] = {
            "active": False,
            "fixedResolution": False,
            "ruleCount": 0,
            "ruleErrors": [],
            "restoreResolutionAfterTask": True,
            "imeEnabled": False,
            "imeLockEnglish": False,
            "imeRestoreAfterTask": True,
            "hookErrors": [],
        }
        try:
            snapshot = await asyncio.to_thread(self._runtime_status)
            cfg = snapshot.get("config") if isinstance(snapshot.get("config"), dict) else {}
            hooks = snapshot.get("hooks") if isinstance(snapshot.get("hooks"), dict) else {}
            rules = cfg.get("rules") if isinstance(cfg.get("rules"), list) else []
            runtime_view = {
                "active": bool(snapshot.get("active")),
                "fixedResolution": bool(cfg.get("fixedResolution", False)),
                "ruleCount": len(rules),
                "ruleErrors": [str(item) for item in (cfg.get("ruleErrors") or [])],
                "restoreResolutionAfterTask": bool(
                    cfg.get("restoreResolutionAfterTask", True)
                ),
                "imeEnabled": bool(cfg.get("imeEnabled", False)),
                "imeLockEnglish": bool(cfg.get("imeLockEnglish", False)),
                "imeRestoreAfterTask": bool(cfg.get("imeRestoreAfterTask", True)),
                "hookErrors": [str(item) for item in (hooks.get("errors") or [])],
            }
        except Exception:
            mark_failed("runtime")
            logger.exception("bettermas: 读取任务期护航总览失败")

        activity_view: dict[str, Any] = {
            "enabled": False,
            "autoSync": False,
            "games": [],
            "summary": {
                "total": 0,
                "ongoing": 0,
                "ending": 0,
                "upcoming": 0,
                "ended": 0,
            },
            "lastSyncAt": None,
            "syncOk": False,
            "syncMessage": "",
            "failedGames": [],
        }
        try:
            view = await asyncio.to_thread(self._activity_view)
            summary_raw = view.get("summary") if isinstance(view.get("summary"), dict) else {}
            sync = view.get("sync") if isinstance(view.get("sync"), dict) else {}
            games = [
                activity_calendar.game_label(item)
                for item in (view.get("games") or [])
                if str(item or "").strip()
            ]
            failed_games = [
                activity_calendar.game_label(item)
                for item in (sync.get("failedGames") or [])
                if str(item or "").strip()
            ]
            activity_view = {
                "enabled": bool(view.get("enabled")),
                "autoSync": bool(view.get("autoSync")),
                "games": games,
                "summary": {
                    key: int(summary_raw.get(key) or 0)
                    for key in ("total", "ongoing", "ending", "upcoming", "ended")
                },
                "lastSyncAt": str(sync.get("lastAt") or "") or None,
                "syncOk": bool(sync.get("ok")),
                "syncMessage": str(sync.get("message") or ""),
                "failedGames": failed_games,
            }
        except Exception:
            mark_failed("activity")
            logger.exception("bettermas: 读取活动日历总览失败")

        log_view: dict[str, Any] = {
            "enabled": False,
            "days": 0,
            "lastScanAt": "",
            "entries": 0,
            "materials": 0,
            "qty": 0,
            "sources": 0,
            "topMaterials": [],
        }
        try:
            payload = await asyncio.to_thread(self._log_summary_payload)
            totals = payload.get("totals") if isinstance(payload.get("totals"), dict) else {}
            materials = payload.get("materials") if isinstance(payload.get("materials"), list) else []
            log_view = {
                "enabled": bool(payload.get("enabled")),
                "days": int(payload.get("days") or 0),
                "lastScanAt": str(payload.get("lastScanAt") or ""),
                "entries": int(totals.get("entries") or 0),
                "materials": int(totals.get("materials") or 0),
                "qty": int(totals.get("qty") or 0),
                "sources": len(payload.get("sources") or []),
                "topMaterials": [
                    {"name": str(item.get("name") or ""), "qty": int(item.get("qty") or 0)}
                    for item in materials[:4]
                    if isinstance(item, dict) and str(item.get("name") or "").strip()
                ],
            }
        except Exception:
            mark_failed("log")
            logger.exception("bettermas: 读取日志汇总总览失败")

        signflow_view: dict[str, Any] = {
            "enabled": False,
            "dailyTime": "",
            "autoOnStartup": False,
            "autoOnScriptRun": False,
            "nextDueIn": None,
            "accounts": 0,
            "enabledAccounts": 0,
            "communities": [],
            "summary": {
                "total": 0,
                "pending": 0,
                "running": 0,
                "waiting": 0,
                "done": 0,
                "failed": 0,
                "blocked": 0,
            },
        }
        try:
            service = self._get_signflow()
            snapshot = await service.snapshot()
            accounts = await asyncio.to_thread(service.accounts_public)
            coin_switches = {
                "miyoushe": bool(snapshot.get("miyousheCoin")),
                "kuro": bool(snapshot.get("kuroCoin")),
                "taygedo": bool(snapshot.get("taygedoCoin")),
                "skland": False,
            }
            game_options = (
                snapshot.get("gameOptions")
                if isinstance(snapshot.get("gameOptions"), list)
                else []
            )
            game_keys_by_platform: dict[str, list[str]] = {}
            for option in game_options:
                if not isinstance(option, dict):
                    continue
                provider = str(option.get("provider") or "").strip()
                key = str(option.get("key") or "").strip()
                if provider and key:
                    game_keys_by_platform.setdefault(provider, []).append(key)

            def community_enabled(row: Any, platform: str, token_field: str) -> bool:
                if not isinstance(row, dict) or not bool(row.get("enabled")):
                    return False
                tokens = row.get("tokens")
                if not isinstance(tokens, dict) or not bool(tokens.get(token_field)):
                    return False
                switches = row.get("gameSwitches")
                switches = switches if isinstance(switches, dict) else {}
                game_keys = game_keys_by_platform.get(platform) or []
                if game_keys:
                    game_enabled = any(
                        bool(switches.get(key, key != f"{platform}:cloud"))
                        for key in game_keys
                    )
                else:
                    game_enabled = any(
                        bool(value)
                        for key, value in switches.items()
                        if str(key).startswith(f"{platform}:")
                    ) or not any(
                        str(key).startswith(f"{platform}:") for key in switches
                    )
                return game_enabled or coin_switches.get(platform, False)

            enabled_communities = [
                platform
                for platform, token_field in (
                    ("miyoushe", "MiyousheToken"),
                    ("skland", "SklandToken"),
                    ("kuro", "KuroToken"),
                    ("taygedo", "TaygedoToken"),
                )
                if any(
                    community_enabled(row, platform, token_field) for row in accounts
                )
            ]
            summary_raw = (
                snapshot.get("summary") if isinstance(snapshot.get("summary"), dict) else {}
            )
            next_due = snapshot.get("nextDueIn")
            try:
                next_due_value = None if next_due is None else float(next_due)
            except (TypeError, ValueError):
                next_due_value = None
            signflow_view = {
                "enabled": bool(snapshot.get("enabled")),
                "dailyTime": str(snapshot.get("dailyTime") or ""),
                "autoOnStartup": bool(snapshot.get("autoOnStartup")),
                "autoOnScriptRun": bool(snapshot.get("autoOnScriptRun")),
                "nextDueIn": next_due_value,
                "accounts": len(accounts),
                "enabledAccounts": sum(
                    1
                    for row in accounts
                    if isinstance(row, dict) and bool(row.get("enabled"))
                ),
                "communities": enabled_communities,
                "summary": {
                    key: int(summary_raw.get(key) or 0)
                    for key in (
                        "total",
                        "pending",
                        "running",
                        "waiting",
                        "done",
                        "failed",
                        "blocked",
                    )
                },
            }
        except Exception:
            mark_failed("signflow")
            logger.exception("bettermas: 读取内置签到总览失败")

        recorder_view: dict[str, Any] = {
            "enabled": False,
            "state": "stopped",
            "messageKey": "idle",
            "messageDetail": "",
            "lastFailed": False,
            "lastPath": "",
            "lastSnapshotPath": "",
            "autoSnapshotOnLogError": True,
            "resolution": "original",
            "fps": 30,
            "bufferSeconds": 60,
            "segmentSeconds": 8,
            "showCursor": True,
            "hardwareEncoding": True,
            "saveDir": "",
            "effectiveSaveDir": "",
            "saveDirError": "",
        }
        try:
            recorder_view = self._recorder_snapshot()
        except Exception:
            mark_failed("recorder")
            logger.exception("bettermas: 读取失败录屏总览失败")

        qqbot_view: dict[str, Any] = {
            "enabled": False,
            "supported": False,
            "hooked": False,
            "hostBound": False,
            "hostEnabled": False,
            "gatewayOnline": False,
            "adminName": "",
            "adminMasked": "",
            "panelState": "disabled",
            "panelReady": False,
            "lastError": "",
            "capabilities": {
                "taskControl": False,
                "pluginManage": False,
                "highRisk": False,
            },
        }
        try:
            snapshot = self._get_qq_control().snapshot()
            qqbot_view = {
                "enabled": bool(snapshot.get("enabled", True)),
                "supported": bool(snapshot.get("supported")),
                "hooked": bool(snapshot.get("hooked")),
                "hostBound": bool(snapshot.get("hostBound")),
                "hostEnabled": bool(snapshot.get("hostEnabled")),
                "gatewayOnline": bool(snapshot.get("gatewayOnline")),
                "adminName": str(snapshot.get("adminName") or ""),
                "adminMasked": str(snapshot.get("adminMasked") or ""),
                "panelState": str(snapshot.get("panelState") or "pending"),
                "panelReady": bool(snapshot.get("panelReady")),
                "lastError": str(snapshot.get("lastError") or ""),
                "capabilities": {
                    "taskControl": bool(
                        (snapshot.get("capabilities") or {}).get("taskControl", False)
                    ),
                    "pluginManage": bool(
                        (snapshot.get("capabilities") or {}).get("pluginManage", False)
                    ),
                    "highRisk": bool(
                        (snapshot.get("capabilities") or {}).get("highRisk", False)
                    ),
                },
            }
        except Exception:
            mark_failed("qqbot")
            logger.exception("bettermas: 读取 QQ 机器人总览失败")

        return {
            "version": _plugin_version(),
            "settingsRecordUid": self._settings_record_uid(),
            "generatedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
            "errors": errors,
            "autoLogin": auto_login,
            "runtime": runtime_view,
            "activity": activity_view,
            "log": log_view,
            "signflow": signflow_view,
            "recorder": recorder_view,
            "qqbot": qqbot_view,
        }

    @plugin_route("/overview")
    async def overview(self) -> dict[str, Any]:
        try:
            data = await self._overview_payload()
        except Exception as exc:
            logger.exception("bettermas: 读取工具页信息总览失败")
            return {"code": 500, "status": "error", "message": str(exc)}
        return {"code": 200, "status": "success", "data": data}

    @plugin_route("/catalog")
    async def catalog(self) -> dict[str, Any]:
        try:
            data = await asyncio.to_thread(build_catalog)
        except Exception as exc:
            logger.exception("bettermas: 读取脚本 / 游戏进程目录失败")
            return {"code": 500, "status": "error", "message": str(exc)}
        return {"code": 200, "status": "success", "data": data}

    @plugin_route("/log_summary")
    async def log_summary_state(self) -> dict[str, Any]:
        try:
            data = await asyncio.to_thread(self._log_summary_payload)
        except Exception as exc:
            logger.exception("bettermas: 读取日志汇总失败")
            return {"code": 500, "status": "error", "message": str(exc)}
        return {"code": 200, "status": "success", "data": data}

    @plugin_route("/log_summary/scan", methods=["POST"])
    async def log_summary_scan(self, request: Any) -> dict[str, Any]:
        if not _verify_settings_request(request, self):
            return {"code": 403, "status": "error", "message": "无权读取日志汇总"}

        body = await _read_json_object(request)
        if body is None:
            return {"code": 400, "status": "error", "message": "请求格式不正确"}

        enabled, auto_after_task, configured_days, attach = self._log_summary_settings()
        days = log_summary._clamp_days(body.get("days", configured_days))
        try:
            data = await asyncio.to_thread(
                lambda: log_summary.scan_logs(self._data_dir(), days=days)
            )
        except Exception as exc:
            logger.exception("bettermas: 读取日志汇总失败")
            return {"code": 500, "status": "error", "message": str(exc)}
        data = await asyncio.to_thread(
            lambda: log_summary.build_payload(
                log_summary.load_store(self._data_dir()),
                days=days,
                enabled=enabled,
                auto_after_task=auto_after_task,
                attach_to_notification=attach,
                data_dir=self._data_dir(),
            )
        )
        return {"code": 200, "status": "success", "data": data}

    @plugin_route("/log_summary/notify", methods=["POST"])
    async def log_summary_notify(self, request: Any) -> dict[str, Any]:
        if not _verify_settings_request(request, self):
            return {"code": 403, "status": "error", "message": "无权发送日志汇总"}

        body = await _read_json_object(request)
        if body is None:
            return {"code": 400, "status": "error", "message": "请求格式不正确"}
        _enabled, _auto, configured_days, _attach = self._log_summary_settings()
        days = log_summary._clamp_days(body.get("days", configured_days))
        try:
            from . import log_summary_image

            data = await log_summary_image.send_summary_notifications(
                self._data_dir(), days=days, attempts=2, retry_delay=1.5
            )
        except Exception as exc:
            logger.exception("bettermas: 发送日志汇总图失败")
            return {"code": 500, "status": "error", "message": str(exc)}
        return {"code": 200, "status": "success", "data": data}

    @plugin_route("/log_summary/clear", methods=["POST"])
    async def log_summary_clear(self, request: Any) -> dict[str, Any]:
        if not _verify_settings_request(request, self):
            return {"code": 403, "status": "error", "message": "无权清空日志汇总"}

        try:
            await asyncio.to_thread(log_summary.clear_store, self._data_dir())
            data = await asyncio.to_thread(self._log_summary_payload)
        except Exception as exc:
            logger.exception("bettermas: 清空日志汇总失败")
            return {"code": 500, "status": "error", "message": str(exc)}
        return {"code": 200, "status": "success", "data": data}

    def _activity_settings(self) -> tuple[bool, bool, list[str], bool]:
        cfg = getattr(self, "config", None)
        group = getattr(cfg, "ActivityCalendar", None)
        enabled = bool(getattr(group, "Enabled", False))
        auto_sync = bool(getattr(group, "AutoSync", True))
        games = activity_calendar.parse_games(getattr(group, "Games", ""))
        attach = bool(getattr(group, "AttachToNotification", False))
        return enabled, auto_sync, games, attach

    def _activity_view(self) -> dict[str, Any]:
        enabled, auto_sync, games, attach = self._activity_settings()
        store = activity_calendar.load_store(self._data_dir())
        now = datetime.now(activity_calendar.UTC8)
        return activity_calendar.build_view(
            store,
            enabled=enabled,
            auto_sync=auto_sync,
            attach_to_notification=attach,
            games=games,
            cooldown_minutes=activity_calendar.AUTO_SYNC_COOLDOWN_MINUTES,
            now=now,
        )

    async def _run_activity_sync(
        self, games: list[str], *, manual: bool = True
    ) -> dict[str, Any]:
        async with self._activity_lock:
            store = activity_calendar.load_store(self._data_dir())
            now = datetime.now(activity_calendar.UTC8)
            if not manual and activity_calendar.is_sync_fresh(
                store,
                now,
                cooldown_minutes=activity_calendar.AUTO_SYNC_COOLDOWN_MINUTES,
                games=games,
            ):
                sync = store.get("sync") if isinstance(store.get("sync"), dict) else {}
                selected = set(games)
                total = sum(
                    1
                    for row in (store.get("activities") or [])
                    if isinstance(row, dict) and row.get("game") in selected
                )
                return {
                    "lastAt": str(sync.get("lastAt") or store.get("lastSyncAt") or activity_calendar.iso(now)),
                    "ok": bool(sync.get("ok", False)),
                    "available": bool(sync.get("available", True)),
                    "skipped": True,
                    "cached": True,
                    "games": list(games),
                    "failedGames": list(sync.get("failedGames") or []),
                    "message": (
                        f"距上次同步不足 {activity_calendar.AUTO_SYNC_COOLDOWN_MINUTES} 分钟，"
                        "已使用缓存（不重复更新）"
                    ),
                    "created": 0,
                    "updated": 0,
                    "removed": 0,
                    "total": total,
                }
            activities, outcome = await activity_calendar.sync_activities(
                games,
                store.get("activities") or [],
                now,
                cache_dir=activity_calendar.cover_cache_dir(self._data_dir()),
            )
            store["activities"] = activities
            store["lastSyncAt"] = outcome["lastAt"]
            store["sync"] = outcome
            await asyncio.to_thread(activity_calendar.save_store, self._data_dir(), store)
            return outcome

    def _start_activity_loop(self) -> None:
        if self._activity_task is not None and not self._activity_task.done():
            return
        try:
            self._activity_task = asyncio.create_task(self._activity_loop())
        except RuntimeError:  # pragma: no cover
            self._activity_task = None
            logger.exception("bettermas: 启动活动日历自动同步失败")

    def _stop_activity_loop(self) -> None:
        task = self._activity_task
        self._activity_task = None
        if task is not None and not task.done():
            task.cancel()

    async def _activity_auto_tick(self) -> None:
        if self._activity_startup_sync_done:
            return
        _enabled, auto_sync, games, _attach = self._activity_settings()
        store = activity_calendar.load_store(self._data_dir())
        now = datetime.now(activity_calendar.UTC8)
        done, action = activity_calendar.plan_startup_sync(
            self._activity_startup_sync_done,
            store,
            auto_sync=auto_sync,
            games=games,
            now=now,
            cooldown_minutes=activity_calendar.AUTO_SYNC_COOLDOWN_MINUTES,
        )
        self._activity_startup_sync_done = done
        if action == "cached":
            logger.info(
                "bettermas: 活动日历距上次成功同步不足 %s 分钟，跳过启动自动同步",
                activity_calendar.AUTO_SYNC_COOLDOWN_MINUTES,
            )
            return
        if action != "sync":
            return
        outcome = await self._run_activity_sync(games, manual=False)
        logger.info("bettermas: 活动日历启动自动同步：%s", outcome.get("message") or "")

    async def _activity_loop(self) -> None:
        try:
            while not self._activity_startup_sync_done:
                try:
                    await self._activity_auto_tick()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("bettermas: 活动日历自动同步失败")
                if self._activity_startup_sync_done:
                    break
                await asyncio.sleep(20)
        except asyncio.CancelledError:
            return

    @plugin_route("/activity_calendar")
    async def activity_calendar_state(self) -> dict[str, Any]:
        try:
            data = await asyncio.to_thread(self._activity_view)
        except Exception as exc:
            logger.exception("bettermas: 读取活动日历失败")
            return {"code": 500, "status": "error", "message": str(exc)}
        return {"code": 200, "status": "success", "data": data}

    @plugin_route("/activity_calendar/cover")
    async def activity_calendar_cover(self, request: Any) -> Response:
        name = request.query_params.get("file", "")
        path = activity_calendar.cover_file_path(self._data_dir(), name)
        if path is None or not path.is_file():
            return Response(status_code=404)
        try:
            content = await asyncio.to_thread(path.read_bytes)
        except OSError:
            return Response(status_code=404)
        return Response(
            content=content,
            media_type=activity_calendar.cover_media_type(name),
            headers={"Cache-Control": "public, max-age=86400"},
        )

    @plugin_route("/activity_calendar/sync", methods=["POST"])
    async def activity_calendar_sync(self, request: Any) -> dict[str, Any]:
        if not _verify_settings_request(request, self):
            return {"code": 403, "status": "error", "message": "无权同步活动日历"}

        _enabled, _auto_sync, games, _attach = self._activity_settings()
        if not games:
            return {"code": 400, "status": "error", "message": "请先选择要同步活动的游戏"}
        body = await _read_json_object(request)
        manual = bool(body.get("manual", False)) if isinstance(body, dict) else False
        try:
            outcome = await self._run_activity_sync(games, manual=manual)
            data = await asyncio.to_thread(self._activity_view)
        except Exception as exc:
            logger.exception("bettermas: 同步活动日历失败")
            return {"code": 500, "status": "error", "message": str(exc)}
        message = str(outcome.get("message") or ("同步完成" if outcome.get("ok") else "同步失败"))
        return {
            "code": 200,
            "status": "success",
            "message": message,
            "skipped": bool(outcome.get("skipped")),
            "data": data,
        }

    @plugin_route("/activity_calendar/notify", methods=["POST"])
    async def activity_calendar_notify(self, request: Any) -> dict[str, Any]:
        if not _verify_settings_request(request, self):
            return {"code": 403, "status": "error", "message": "无权发送活动通知"}
        try:
            data = await asyncio.to_thread(self._activity_view)
            result = await activity_calendar.send_activity_notification(
                data,
                cover_dir=activity_calendar.cover_cache_dir(self._data_dir()),
            )
        except Exception as exc:
            logger.exception("bettermas: 发送活动通知失败")
            return {"code": 500, "status": "error", "message": str(exc)}
        if result.get("ok") or result.get("skipped"):
            return {
                "code": 200,
                "status": "success",
                "message": str(result.get("message") or ""),
                "skipped": bool(result.get("skipped")),
                "data": data,
            }
        return {
            "code": 500,
            "status": "error",
            "message": str(result.get("message") or "活动通知发送失败"),
            "data": data,
        }

    def _signflow_settings(self) -> SignFlowSettings:

        cfg = getattr(getattr(self, "config", None), "SignFlow", None)
        auto_startup = bool(getattr(cfg, "AutoOnStartup", True))
        auto_script = bool(getattr(cfg, "AutoOnScriptRun", False))
        if auto_startup and auto_script:
            auto_script = False
        return SignFlowSettings(
            enabled=bool(getattr(cfg, "Enabled", False)),
            reset_hour=4,
            max_attempts=3,
            notify=bool(getattr(cfg, "Notify", True)),
            auto_on_startup=auto_startup,
            auto_on_script_run=auto_script,
            miyoushe_coin=bool(getattr(cfg, "MiyousheCoin", False)),
            kuro_coin=bool(getattr(cfg, "KuroCoin", False)),
            taygedo_coin=bool(getattr(cfg, "TaygedoCoin", False)),
            captcha_auto=bool(getattr(cfg, "CaptchaAuto", True)),
            auto_refresh_credentials=bool(
                getattr(cfg, "AutoRefreshCredentials", True)
            ),
        )

    async def _signflow_captcha_solver(self, challenge: dict[str, Any]) -> dict[str, Any] | None:

        settings = self._signflow_settings()
        if not settings.captcha_auto:
            return None
        from .signflow.captcha import solve_challenge

        logger.info(
            "bettermas: signflow 自动人机验证开始（mode=%s）",
            str(challenge.get("mode") or "") if isinstance(challenge, dict) else "",
        )
        return await solve_challenge(challenge)

    def _get_signflow(self) -> SignFlowService:

        if self._signflow is None:
            base_dir = self._data_dir()
            data_root = base_dir.parent
            config_root: Path | None = None
            try:
                from auto_mas_core import Config

                data_root = Path(str(Config.data_path))
                raw_config_path = getattr(Config, "config_path", None)
                if raw_config_path:
                    config_root = Path(str(raw_config_path))
            except Exception:
                logger.debug(
                    "bettermas: 读取宿主配置路径失败，signflow 仅使用 bettermas 数据目录"
                )
            self._signflow = SignFlowService(
                base_dir / "signflow",
                settings_provider=self._signflow_settings,
                signflow_accounts_file=data_root / "signflow" / "accounts.json",
                legacy_config_dir=config_root,
            )
            self._arknights_service = None
            try:
                self._signflow.register_builtin_providers()
            except Exception:
                logger.exception("bettermas: 注册内置签到平台协议失败")
        return self._signflow

    def _get_arknights(self) -> Any:

        service = self._get_signflow()
        if self._arknights_service is None:
            from .signflow.arknights import ArknightsService

            self._arknights_service = ArknightsService(service)
        return self._arknights_service

    async def skland_roles(self) -> list[dict[str, str]]:

        return await self._get_arknights().roles()

    async def skland_progression(
        self,
        account_uid: str,
        game_uid: str,
        *,
        force: bool = False,
        fallback_to_cached: bool = False,
    ) -> tuple[dict[str, object], int] | None:

        return await self._get_arknights().progression(
            account_uid,
            game_uid,
            force=force,
            fallback_to_cached=fallback_to_cached,
        )

    def _start_signflow_loop(self) -> None:
        if self._signflow_task is not None and not self._signflow_task.done():
            return
        try:
            self._get_signflow().engine.wake()
        except Exception:
            logger.exception("bettermas: 初始化 signflow 失败")
            return
        self._signflow_task = asyncio.create_task(
            self._signflow_loop(), name="bettermas-signflow"
        )

    async def _stop_signflow_loop(self) -> None:
        task = self._signflow_task
        self._signflow_task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.exception("bettermas: 停止 signflow 调度循环异常")
        service = self._signflow
        self._signflow = None
        self._arknights_service = None
        if service is not None:
            try:
                await service.stop()
            except Exception:
                logger.exception("bettermas: 停止 signflow 服务失败")

    def _spawn_signflow_bg(self, coro: Any, name: str) -> asyncio.Task[Any] | None:
        try:
            task = asyncio.create_task(coro, name=name)
        except RuntimeError:
            return None
        self._signflow_bg_tasks.add(task)

        def _done(finished: asyncio.Task[Any]) -> None:
            self._signflow_bg_tasks.discard(finished)
            try:
                finished.result()
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.exception("bettermas: signflow 后台任务 %s 异常", name)

        task.add_done_callback(_done)
        return task

    def _schedule_signflow_trigger(self, reason: str) -> None:

        try:
            settings = self._signflow_settings()
        except Exception:
            logger.debug("bettermas: 读取 signflow 触发设置失败", exc_info=True)
            return
        if not settings.enabled:
            return
        if reason == "startup" and not settings.auto_on_startup:
            return
        if reason == "script" and not settings.auto_on_script_run:
            return
        if self._signflow_trigger_lock is not None and self._signflow_trigger_lock.locked():
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        self._spawn_signflow_bg(
            self._run_signflow_trigger(reason), f"bettermas-signflow-trigger-{reason}"
        )

    async def _run_signflow_trigger(self, reason: str) -> None:
        if self._signflow_trigger_lock is None:
            self._signflow_trigger_lock = asyncio.Lock()
        if self._signflow_trigger_lock.locked():
            return
        async with self._signflow_trigger_lock:
            service = self._get_signflow()
            try:
                triggered = await service.trigger_all()
            except Exception:
                logger.exception("bettermas: signflow 自动触发失败（%s）", reason)
                return
            if not triggered:
                logger.debug("bettermas: signflow 自动触发（%s）没有待签到目标", reason)
                return
            logger.info(
                "bettermas: signflow 自动触发（%s）已启动 %s 个目标", reason, len(triggered)
            )
            service.engine.wake()
            await service.engine.wait_idle()
            await self._notify_signflow_round(triggered)

    async def _watch_signflow_round(self, triggered: list[str]) -> None:
        if not triggered:
            return
        if self._signflow_trigger_lock is None:
            self._signflow_trigger_lock = asyncio.Lock()
        if self._signflow_trigger_lock.locked():
            return
        async with self._signflow_trigger_lock:
            service = self._get_signflow()
            await service.engine.wait_idle()
            await self._notify_signflow_round(triggered)

    async def _notify_signflow_round(self, triggered: list[str]) -> None:
        try:
            settings = self._signflow_settings()
            if not settings.notify:
                return
            from .signflow.notify import send_signflow_notification

            snapshot = await self._get_signflow().snapshot()
            result = await send_signflow_notification(snapshot, triggered)
            if not result.get("ok"):
                if not result.get("skipped"):
                    logger.warning(
                        "bettermas: signflow 签到结果通知未发送：%s",
                        result.get("message") or result.get("reason") or "未知原因",
                    )
                return
            logger.info("bettermas: 已随通知发送签到结果（%s 个渠道）", result.get("sent"))
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("bettermas: 发送 signflow 签到结果通知失败")

    def _signflow_qr_manager(self) -> Any:
        if self._signflow_qr is None:
            from .signflow.qr import QrLoginManager

            service = self._get_signflow()
            self._signflow_qr = QrLoginManager(
                pending_store=service.pending_tokens,
                token_writer=service.apply_login_token,
            )
        return self._signflow_qr

    def _signflow_sms_manager(self) -> Any:
        if self._signflow_sms is None:
            from .signflow.sms import SmsLoginManager

            service = self._get_signflow()
            self._signflow_sms = SmsLoginManager(
                pending_store=service.pending_tokens,
                token_writer=service.apply_login_token,
                captcha_solver=self._signflow_captcha_solver,
            )
        return self._signflow_sms

    async def _signflow_loop(self) -> None:

        try:
            engine = self._get_signflow().engine
            while True:
                engine.clear_wake()
                try:
                    await engine.run_due()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("bettermas: signflow 调度巡检失败")
                delay = engine.seconds_to_next_due()
                timeout = (
                    60.0 if delay is None else max(0.0, min(60.0, float(delay)))
                )
                await engine.wait_wake(timeout)
        except asyncio.CancelledError:
            return

    @plugin_route("/signflow")
    async def signflow_state(self) -> dict[str, Any]:
        try:
            data = await self._get_signflow().snapshot()
        except Exception as exc:
            logger.exception("bettermas: 读取 signflow 状态失败")
            return {"code": 500, "status": "error", "message": str(exc)}
        return {"code": 200, "status": "success", "data": data}

    @plugin_route("/signflow/run", methods=["POST"])
    async def signflow_run(self, request: Any) -> dict[str, Any]:
        if not _verify_settings_request(request, self):
            return {"code": 403, "status": "error", "message": "无权执行签到"}
        body = await _read_json_object(request)
        payload = body if isinstance(body, dict) else {}
        force = bool(payload.get("force", False))
        target_id = str(payload.get("targetId", "") or "").strip()
        service = self._get_signflow()
        started = False
        try:
            if target_id:
                record = await service.start_target(target_id, force=force)
                started = bool(record) and record.get("state") == "running"
                triggered: list[str] = [target_id] if started else []
            else:
                triggered = list(await service.start_all(force=force))
                started = bool(triggered)
            service.engine.wake()
            if triggered:
                self._spawn_signflow_bg(
                    self._watch_signflow_round(list(triggered)),
                    "bettermas-signflow-notify",
                )
            data = await service.snapshot()
        except KeyError as exc:
            return {"code": 404, "status": "error", "message": str(exc)}
        except SignFlowBusyError as exc:
            return {"code": 409, "status": "error", "message": str(exc)}
        except ValueError as exc:
            return {"code": 422, "status": "error", "message": str(exc)}
        except Exception as exc:
            logger.exception("bettermas: 手动执行 signflow 失败")
            return {"code": 500, "status": "error", "message": str(exc)}
        return {
            "code": 200,
            "status": "success",
            "message": "已开始执行签到" if started else "当前没有需要执行的签到目标",
            "data": data,
        }

    @plugin_route("/signflow/reset", methods=["POST"])
    async def signflow_reset(self, request: Any) -> dict[str, Any]:
        if not _verify_settings_request(request, self):
            return {"code": 403, "status": "error", "message": "无权重置签到状态"}
        body = await _read_json_object(request)
        payload = body if isinstance(body, dict) else {}
        target_id = str(payload.get("targetId", "") or "").strip()
        if not target_id:
            return {"code": 400, "status": "error", "message": "缺少 targetId"}
        service = self._get_signflow()
        try:
            await service.reset_target(target_id)
            service.engine.wake()
            data = await service.snapshot()
        except KeyError as exc:
            return {"code": 404, "status": "error", "message": str(exc)}
        except SignFlowBusyError as exc:
            return {"code": 409, "status": "error", "message": str(exc)}
        except Exception as exc:
            logger.exception("bettermas: 重置 signflow 目标失败")
            return {"code": 500, "status": "error", "message": str(exc)}
        return {
            "code": 200,
            "status": "success",
            "message": "已重置该目标的签到状态",
            "data": data,
        }

    @plugin_route("/signflow/migrate", methods=["POST"])
    async def signflow_migrate(self, request: Any) -> dict[str, Any]:
        if not _verify_settings_request(request, self):
            return {"code": 403, "status": "error", "message": "无权迁移签到账号"}
        body = await _read_json_object(request)
        payload = body if isinstance(body, dict) else {}
        force = bool(payload.get("force", False))
        service = self._get_signflow()
        try:
            report = await asyncio.to_thread(service.auto_migrate, force=force)
            service.engine.wake()
            data = await service.snapshot()
        except Exception as exc:
            logger.exception("bettermas: 迁移 signflow 账号失败")
            return {"code": 500, "status": "error", "message": str(exc)}
        if report.imported:
            message = f"已从旧版本接管 {report.imported} 个账号（来源：{report.source}）"
        elif report.total:
            message = f"来源 {report.source} 有 {report.total} 个账号，账号库已是最新"
        elif report.already_done:
            message = "账号库已同步，未发现需要接管的新账号"
        else:
            message = "未找到可迁移的签到账号"
        if report.cache.get("filledLastSignedOn"):
            message += f"，并接管 {report.cache['filledLastSignedOn']} 条旧签到缓存"
        return {
            "code": 200,
            "status": "success",
            "message": message,
            "report": report.to_dict(),
            "data": data,
        }

    @plugin_route("/signflow/notify/test", methods=["POST"])
    async def signflow_notify_test(self, request: Any) -> dict[str, Any]:
        if not _verify_settings_request(request, self):
            return {"code": 403, "status": "error", "message": "无权发送签到测试通知"}
        from .signflow.notify import send_signflow_test_notification

        try:
            result = await send_signflow_test_notification()
        except Exception as exc:
            logger.exception("bettermas: 发送 signflow 测试通知失败")
            return {"code": 500, "status": "error", "message": str(exc)}
        if not result.get("ok"):
            return {
                "code": 502,
                "status": "error",
                "message": str(result.get("message") or "测试通知发送失败"),
            }
        return {
            "code": 200,
            "status": "success",
            "message": str(result.get("message") or "测试通知已发送"),
            "data": result,
        }

    @plugin_route("/signflow/wake", methods=["POST"])
    async def signflow_wake(self, request: Any) -> dict[str, Any]:
        if not _verify_settings_request(request, self):
            return {"code": 403, "status": "error", "message": "无权刷新签到调度"}
        service = self._get_signflow()
        try:
            service.engine.wake()
            data = await service.snapshot()
        except Exception as exc:
            logger.exception("bettermas: 刷新 signflow 调度失败")
            return {"code": 500, "status": "error", "message": str(exc)}
        return {"code": 200, "status": "success", "data": data}

    @plugin_route("/signflow/accounts/save", methods=["POST"])
    async def signflow_account_save(self, request: Any) -> dict[str, Any]:
        if not _verify_settings_request(request, self):
            return {"code": 403, "status": "error", "message": "无权修改签到账号"}
        body = await _read_json_object(request)
        if body is None:
            return {"code": 400, "status": "error", "message": "请求格式不正确"}
        service = self._get_signflow()
        try:
            manual_tokens = body.get("tokens")
            if isinstance(manual_tokens, dict) and manual_tokens:
                validation = await asyncio.to_thread(
                    service.validate_credentials, manual_tokens
                )
                invalid = [
                    item
                    for item in validation.get("items", {}).values()
                    if not item.get("valid")
                ]
                if invalid:
                    first = invalid[0]
                    label = str(first.get("platformLabel") or first.get("field") or "凭据")
                    message = str(first.get("message") or "凭据格式无效")
                    return {"code": 422, "status": "error", "message": f"{label}：{message}"}
            account, changed_tokens = await asyncio.to_thread(
                service.save_account_ex, body
            )
            if changed_tokens and account.get("uid"):
                await service.reset_login_blocked_targets(
                    str(account["uid"]), token_fields=changed_tokens
                )
            service.engine.wake()
            data = await service.snapshot()
        except ValueError as exc:
            return {"code": 422, "status": "error", "message": str(exc)}
        except Exception as exc:
            logger.exception("bettermas: 保存 signflow 账号失败")
            return {"code": 500, "status": "error", "message": str(exc)}
        return {
            "code": 200,
            "status": "success",
            "message": "账号已保存",
            "account": account,
            "data": data,
        }

    @plugin_route("/signflow/accounts/detail", methods=["POST"])
    async def signflow_account_detail(self, request: Any) -> dict[str, Any]:
        if not _verify_settings_request(request, self):
            return {"code": 403, "status": "error", "message": "无权查看签到账号"}
        body = await _read_json_object(request)
        payload = body if isinstance(body, dict) else {}
        uid = str(payload.get("uid", "") or "").strip()
        if not uid:
            return {"code": 400, "status": "error", "message": "缺少 uid"}
        service = self._get_signflow()
        try:
            account = await asyncio.to_thread(service.account_detail, uid)
        except KeyError as exc:
            return {"code": 404, "status": "error", "message": str(exc)}
        except Exception as exc:
            logger.exception("bettermas: 读取 signflow 账号详情失败")
            return {"code": 500, "status": "error", "message": str(exc)}
        return {
            "code": 200,
            "status": "success",
            "data": account,
        }

    @plugin_route("/signflow/accounts/delete", methods=["POST"])
    async def signflow_account_delete(self, request: Any) -> dict[str, Any]:
        if not _verify_settings_request(request, self):
            return {"code": 403, "status": "error", "message": "无权删除签到账号"}
        body = await _read_json_object(request)
        payload = body if isinstance(body, dict) else {}
        uid = str(payload.get("uid", "") or "").strip()
        if not uid:
            return {"code": 400, "status": "error", "message": "缺少 uid"}
        service = self._get_signflow()
        try:
            removed = await service.delete_account_and_cancel(uid)
            if not removed:
                return {"code": 404, "status": "error", "message": f"未找到账号：{uid}"}
            service.engine.wake()
            data = await service.snapshot()
        except Exception as exc:
            logger.exception("bettermas: 删除 signflow 账号失败")
            return {"code": 500, "status": "error", "message": str(exc)}
        return {
            "code": 200,
            "status": "success",
            "message": "账号已删除",
            "data": data,
        }

    @plugin_route("/signflow/login/start", methods=["POST"])
    async def signflow_login_start(self, request: Any) -> dict[str, Any]:

        if not _verify_settings_request(request, self):
            return {"code": 403, "status": "error", "message": "无权发起签到登录"}
        body = await _read_json_object(request)
        payload = body if isinstance(body, dict) else {}
        platform = str(payload.get("platform") or "miyoushe").strip().lower()
        uid = str(payload.get("uid") or "").strip()
        try:
            self._get_signflow()
            data = await self._signflow_qr_manager().start(platform, uid)
        except ValueError as exc:
            return {"code": 422, "status": "error", "message": str(exc)}
        except SignError as exc:
            return {"code": 502, "status": "error", "message": str(exc)}
        except Exception as exc:
            logger.exception("bettermas: 发起 signflow 扫码登录失败")
            return {"code": 500, "status": "error", "message": str(exc)}
        return {
            "code": 200,
            "status": "success",
            "message": "二维码已生成",
            "data": data,
        }

    @plugin_route("/signflow/login/qr/start", methods=["POST"])
    async def signflow_login_qr_start(self, request: Any) -> dict[str, Any]:
        return await self.signflow_login_start(request)

    @plugin_route("/signflow/login/qr/poll", methods=["POST"])
    async def signflow_login_qr_poll(self, request: Any) -> dict[str, Any]:
        if not _verify_settings_request(request, self):
            return {"code": 403, "status": "error", "message": "无权查询扫码登录状态"}
        body = await _read_json_object(request)
        payload = body if isinstance(body, dict) else {}
        login_id = str(payload.get("loginId") or "").strip()
        if not login_id:
            return {"code": 400, "status": "error", "message": "缺少 loginId"}
        try:
            data = await self._signflow_qr_manager().poll(login_id)
        except Exception as exc:
            logger.exception("bettermas: 查询 signflow 扫码登录状态失败")
            return {"code": 500, "status": "error", "message": str(exc)}
        return {
            "code": 200 if data.get("status") != "Error" else 502,
            "status": "error" if data.get("status") == "Error" else "success",
            "message": str(data.get("message") or ""),
            "data": data,
        }

    @plugin_route("/signflow/login/qr/cancel", methods=["POST"])
    async def signflow_login_qr_cancel(self, request: Any) -> dict[str, Any]:
        if not _verify_settings_request(request, self):
            return {"code": 403, "status": "error", "message": "无取消扫码登录"}
        body = await _read_json_object(request)
        payload = body if isinstance(body, dict) else {}
        login_id = str(payload.get("loginId") or "").strip()
        cancelled = bool(login_id) and self._signflow_qr_manager().cancel(login_id)
        return {
            "code": 200,
            "status": "success",
            "message": "已取消扫码登录" if cancelled else "扫码会话不存在",
            "cancelled": cancelled,
        }

    @plugin_route("/signflow/login/sms/start", methods=["POST"])
    async def signflow_login_sms_start(self, request: Any) -> dict[str, Any]:
        if not _verify_settings_request(request, self):
            return {"code": 403, "status": "error", "message": "无权发起签到登录"}
        body = await _read_json_object(request)
        payload = body if isinstance(body, dict) else {}
        platform = str(payload.get("platform") or "").strip().lower()
        phone = str(payload.get("phone") or "").strip()
        uid = str(payload.get("uid") or "").strip()
        try:
            self._get_signflow()
            data = self._signflow_sms_manager().start(platform, phone, uid)
        except ValueError as exc:
            return {"code": 422, "status": "error", "message": str(exc)}
        except Exception as exc:
            logger.exception("bettermas: 创建 signflow 验证码登录会话失败")
            return {"code": 500, "status": "error", "message": str(exc)}
        return {
            "code": 200,
            "status": "success",
            "message": "可以发送验证码",
            "data": data,
        }

    @plugin_route("/signflow/login/sms/send", methods=["POST"])
    async def signflow_login_sms_send(self, request: Any) -> dict[str, Any]:
        if not _verify_settings_request(request, self):
            return {"code": 403, "status": "error", "message": "无权发送短信验证码"}
        body = await _read_json_object(request)
        payload = body if isinstance(body, dict) else {}
        login_id = str(payload.get("loginId") or "").strip()
        if not login_id:
            return {"code": 400, "status": "error", "message": "缺少 loginId"}
        verification = payload.get("verification")
        try:
            data = await self._signflow_sms_manager().send(login_id, verification)
        except ValueError as exc:
            return {"code": 422, "status": "error", "message": str(exc)}
        except SignError as exc:
            return {"code": 502, "status": "error", "message": str(exc)}
        except Exception as exc:
            logger.exception("bettermas: 发送 signflow 短信验证码失败")
            return {"code": 502, "status": "error", "message": str(exc)}
        return {
            "code": 200,
            "status": "success",
            "message": str(data.get("message") or "验证码已发送"),
            "data": data,
        }

    @plugin_route("/signflow/login/sms/login", methods=["POST"])
    async def signflow_login_sms_login(self, request: Any) -> dict[str, Any]:
        if not _verify_settings_request(request, self):
            return {"code": 403, "status": "error", "message": "无权完成签到登录"}
        body = await _read_json_object(request)
        payload = body if isinstance(body, dict) else {}
        login_id = str(payload.get("loginId") or "").strip()
        code = str(payload.get("code") or "").strip()
        if not login_id:
            return {"code": 400, "status": "error", "message": "缺少 loginId"}
        try:
            data = await self._signflow_sms_manager().login(login_id, code)
        except ValueError as exc:
            return {"code": 422, "status": "error", "message": str(exc)}
        except SignError as exc:
            return {"code": 502, "status": "error", "message": str(exc)}
        except Exception as exc:
            logger.exception("bettermas: signflow 短信验证码登录失败")
            return {"code": 502, "status": "error", "message": str(exc)}
        return {
            "code": 200,
            "status": "success",
            "message": "登录成功",
            "data": data,
        }

    @plugin_route("/signflow/login/sms/cancel", methods=["POST"])
    async def signflow_login_sms_cancel(self, request: Any) -> dict[str, Any]:
        if not _verify_settings_request(request, self):
            return {"code": 403, "status": "error", "message": "无权取消签到登录"}
        body = await _read_json_object(request)
        payload = body if isinstance(body, dict) else {}
        login_id = str(payload.get("loginId") or "").strip()
        cancelled = bool(login_id) and self._signflow_sms_manager().cancel(login_id)
        return {
            "code": 200,
            "status": "success",
            "message": "已取消验证码登录" if cancelled else "登录会话不存在",
            "cancelled": cancelled,
        }

    @plugin_route("/signflow/credentials/status", methods=["GET"])
    async def signflow_credentials_status(self, request: Any) -> dict[str, Any]:
        if not _verify_settings_request(request, self):
            return {"code": 403, "status": "error", "message": "无权查看签到凭据状态"}
        try:
            data = {"accounts": self._get_signflow().credential_status()}
        except Exception as exc:
            logger.exception("bettermas: 盘点 signflow 凭据状态失败")
            return {"code": 500, "status": "error", "message": str(exc)}
        return {
            "code": 200,
            "status": "success",
            "message": "已盘点凭据状态",
            "data": data,
        }

    @plugin_route("/signflow/credentials/validate", methods=["POST"])
    async def signflow_credentials_validate(self, request: Any) -> dict[str, Any]:
        if not _verify_settings_request(request, self):
            return {"code": 403, "status": "error", "message": "无权校验签到凭据"}
        body = await _read_json_object(request)
        payload = body if isinstance(body, dict) else None
        if payload is None or not isinstance(payload.get("tokens"), dict):
            return {"code": 400, "status": "error", "message": "tokens 必须是对象"}
        service = self._get_signflow()
        try:
            data = await asyncio.to_thread(
                service.validate_credentials, payload["tokens"]
            )
        except ValueError as exc:
            return {"code": 422, "status": "error", "message": str(exc)}
        except Exception as exc:
            logger.exception("bettermas: 校验 signflow 凭据失败")
            return {"code": 500, "status": "error", "message": str(exc)}
        return {
            "code": 200,
            "status": "success",
            "message": "凭据格式有效" if data.get("valid") else "凭据格式不正确",
            "data": data,
        }

    @plugin_route("/signflow/credentials/refresh", methods=["POST"])
    async def signflow_credentials_refresh(self, request: Any) -> dict[str, Any]:
        if not _verify_settings_request(request, self):
            return {"code": 403, "status": "error", "message": "无权刷新签到凭据"}
        body = await _read_json_object(request)
        payload = body if isinstance(body, dict) else {}
        uid = str(payload.get("uid") or "").strip()
        if not uid:
            return {"code": 400, "status": "error", "message": "缺少 uid"}
        fields = payload.get("fields")
        if fields is not None and not isinstance(fields, list):
            return {"code": 400, "status": "error", "message": "fields 必须是数组"}
        service = self._get_signflow()
        try:
            result = await service.refresh_credentials(uid, fields)
        except KeyError as exc:
            return {"code": 404, "status": "error", "message": str(exc).strip("'\"")}
        except ValueError as exc:
            return {"code": 422, "status": "error", "message": str(exc)}
        except Exception:
            logger.exception("bettermas: 刷新 signflow 凭据失败")
            return {"code": 500, "status": "error", "message": "刷新凭据失败，请稍后重试"}
        from .signflow.token_tools import summarize_refresh_result

        items = result.get("items") or []
        outcome = summarize_refresh_result(items)
        refresh = {
            key: outcome[key]
            for key in ("tone", "total", "changed", "unchanged", "failed")
        }
        try:
            data = await service.snapshot()
        except Exception:
            logger.exception("bettermas: 刷新凭据后读取 signflow 状态失败")
            data = {}
        return {
            "code": 200,
            "status": "success",
            "message": outcome["message"],
            "data": data,
            "result": result,
            "refresh": refresh,
        }

    @plugin_route("/signflow/login/password", methods=["POST"])
    async def signflow_login_password(self, request: Any) -> dict[str, Any]:
        if not _verify_settings_request(request, self):
            return {"code": 403, "status": "error", "message": "无权发起签到登录"}
        body = await _read_json_object(request)
        payload = body if isinstance(body, dict) else {}
        platform = str(payload.get("platform") or "taygedo").strip().lower()
        if platform != "taygedo":
            return {"code": 422, "status": "error", "message": "目前仅塔吉多支持账号密码登录"}
        phone = str(payload.get("phone") or "").strip()
        password = str(payload.get("password") or "")
        uid = str(payload.get("uid") or "").strip()
        if not phone:
            return {"code": 422, "status": "error", "message": "请输入塔吉多账号或手机号"}
        if not password:
            return {"code": 422, "status": "error", "message": "请输入塔吉多密码"}
        service = self._get_signflow()
        try:
            data = await service.login_taygedo_with_password(
                phone, password, uid=uid
            )
        except ValueError as exc:
            return {"code": 422, "status": "error", "message": str(exc)}
        except SignError as exc:
            return {"code": 502, "status": "error", "message": str(exc)}
        except Exception:
            logger.exception("bettermas: 塔吉多账号密码登录失败")
            return {"code": 502, "status": "error", "message": "塔吉多登录失败，请稍后重试"}
        return {
            "code": 200,
            "status": "success",
            "message": "登录成功",
            "data": data,
        }

    @plugin_route("/apply", methods=["POST"])
    async def apply(self, request: Any) -> dict[str, Any]:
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

        result = await _run_elevated_helper_async(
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
            "data": _status_payload(),
        }

    @plugin_route("/verify", methods=["POST"])
    async def verify(self, request: Any) -> dict[str, Any]:
        if not _verify_settings_request(request, self):
            return {"code": 403, "status": "error", "message": "无权执行密码校验"}

        body = await _read_json_object(request)
        if body is None:
            return {"code": 400, "status": "error", "message": "请求格式不正确"}

        password = str(body.get("password", "") or "")
        source = "input" if password else "saved"
        payload: dict[str, Any] = {"action": "verify"}
        if password:
            user_name = str(body.get("userName", "") or "").strip()
            if not user_name:
                return {
                    "code": 200,
                    "status": "success",
                    "data": {
                        "source": source,
                        "credential": {"status": "noUser", "win32Error": 0},
                    },
                }
            payload.update(
                {
                    "userName": user_name,
                    "domain": str(body.get("domain", "") or "").strip(),
                    "password": password,
                }
            )

        result = await _run_elevated_helper_async(payload)
        if not result.get("ok"):
            if result.get("cancelled"):
                return {
                    "code": 200,
                    "status": "success",
                    "data": {
                        "source": source,
                        "credential": {"status": "cancelled", "win32Error": 0},
                    },
                }
            return {
                "code": 500,
                "status": "error",
                "message": str(result.get("message") or "密码校验失败"),
            }
        data = result.get("data") if isinstance(result.get("data"), dict) else {}
        return {"code": 200, "status": "success", "data": data}

    @plugin_route("/open", methods=["POST"])
    async def open_tool(self) -> dict[str, Any]:
        exe = _exe_path()
        if exe is None:
            return {
                "code": 404,
                "status": "error",
                "message": "未找到 BetterMas.exe，请重新安装插件",
            }
        result, code = await asyncio.to_thread(_launch_elevated_tool, exe)
        if result <= 32:
            return {
                "code": 500,
                "status": "error",
                "message": f"无法启动设置工具（ShellExecute={result}, error={code}）",
            }
        return {
            "code": 200,
            "status": "success",
            "message": "已打开自动登录设置工具",
            "data": {"exePath": str(exe)},
        }

_DECLARED_SERVICES = dict(BetterMasPlugin.provides_services)
BetterMasPlugin.provides_services = initial_provided_services(
    _DECLARED_SERVICES, _plugin_registry_records()
)

__all__ = ["BetterMasPlugin"]
