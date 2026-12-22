"""自动登录插件的后端：状态读取、设置页应用与独立设置工具。

设计取舍：
- 密码不写入插件配置、日志或前端状态；设置页提交后只写入本机 LSA。
- 应用设置需要管理员权限：由内置 helper 通过 UAC 提权执行，密码放在临时 JSON
  文件中而不是命令行；helper 完成后立即删除临时目录。
- 保留随包 BetterMas.exe 作为独立设置工具，便于排障和离线使用。
"""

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
from typing import Annotated, Any

from auto_mas_core import (
    BasePlugin,
    ConfigGroup,
    PluginConfig,
    UiVisibility,
    plugin_route,
    ui,
)
from fastapi import Response
from pydantic import Field, model_validator

from . import activity_calendar, log_summary
from .catalog import build_catalog
from .runtime import RuntimeController, RuntimeSettings

logger = logging.getLogger("bettermas")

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


def _exe_path() -> Path | None:
    """优先使用包内附带的 BetterMas.exe，便于随插件一起分发。"""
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
    """定位随包附带的提权助手脚本。"""
    candidate = Path(__file__).resolve().parent / "apply_helper.py"
    return candidate if candidate.is_file() else None


def _grant_temp_dir_access(temp_dir: Path) -> None:
    """确保当前用户能读取提权助手写入的文件。

    Python 3.12 的 mkdtemp 在部分受限环境会生成仅含 SYSTEM / Administrators /
    OWNER RIGHTS 的目录 ACL；提权助手创建的结果文件所有者是 Administrators，
    非提权的后端进程无法通过 OWNER RIGHTS 读取。显式授予当前用户继承权限，
    让结果文件继承该 ACE，避免 ``PermissionError``。
    """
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
    except OSError:
        pass


def _run_elevated_helper(payload: dict[str, Any]) -> dict[str, Any]:
    """把设置写入临时 JSON，经 UAC 提权运行 helper，并读取结果。"""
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


def _plugin_version() -> str:
    """读取插件版本：优先包元数据，插件目录加载时回退读取 pyproject.toml。"""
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
    """组装状态接口的 data 字段；密码明文永不离开 LSA。"""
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
    """读取请求体 JSON 对象；格式不对时返回 None。"""
    try:
        body = await request.json()
    except Exception:
        return None
    return body if isinstance(body, dict) else None


def _verify_settings_request(request: Any, plugin: "BetterMasPlugin") -> bool:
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


class ResolutionFields(ConfigGroup):
    """任务期固定游戏分辨率：用 Unity 启动参数 / 游戏窗口校正，不改系统缩放。"""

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
    """任务期输入法：锁定英语（美国），结束后还原。"""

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
        """旧配置没有 Enabled：沿用 LockEnglish 作为总开关，避免升级后功能悄悄失效。"""
        if isinstance(data, dict) and "Enabled" not in data:
            return {**data, "Enabled": bool(data.get("LockEnglish", False))}
        return data


class LogSummaryFields(ConfigGroup):
    """日志汇总：读取各软件日志并按材料累计收集。"""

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
    """活动日历：同步所选游戏的活动起止时间、展示时效台账与时间线。"""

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


class BetterMasConfig(PluginConfig):
    """插件自有配置：自动登录提示 + 任务期护航设置 + 活动日历。"""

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


BetterMasConfig.model_rebuild()


class BetterMasPlugin(BasePlugin):
    """AUTO-MAS 工具页 + 设置页插件：状态面板、账户设置、密码校验与独立设置工具。"""

    config_class = BetterMasConfig

    def __init__(self, config: Any = None, record: Any = None) -> None:
        super().__init__(config=config, record=record)
        self._runtime: RuntimeController | None = None
        self._activity_task: asyncio.Task[None] | None = None
        self._activity_lock = asyncio.Lock()
        self._activity_startup_sync_done = False

    # ── 生命周期：任务期护航 + 活动日历自动同步 ───────────────────────────

    async def on_enable(self) -> None:
        """启用时挂接任务入口，并恢复上次异常中断留下的分辨率 / 输入法改动。"""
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

    async def on_disable(self) -> None:
        """停用时卸载任务入口，并把仍处于锁定中的输入法还原。"""
        self._stop_activity_loop()
        if self._runtime is not None:
            try:
                self._runtime.detach()
            except Exception:
                logger.exception("bettermas: 停用任务期护航失败")

    def _get_runtime(self) -> RuntimeController:
        if self._runtime is None:
            self._runtime = RuntimeController(self._runtime_settings, self._data_dir())
        return self._runtime

    def _runtime_settings(self) -> RuntimeSettings:
        """把宿主 PluginConfig 投影成运行期护航使用的纯数据设置。"""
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
        """当前日志汇总配置：启用、任务结束后自动读取、读取天数、随通知附送。"""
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
            # 还没有扫描过：给出当前可发现的日志来源，让用户知道会读取哪些软件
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
        """运行期 journal 目录：<宿主 data>/bettermas（取不到时退回系统临时目录）。"""
        try:
            from auto_mas_core import Config

            return Path(str(Config.data_path)) / "bettermas"
        except Exception:  # pragma: no cover - 宿主外独立运行时的兜底
            logger.warning("bettermas: 读取宿主 Config.data_path 失败，改用临时目录")
            return Path(tempfile.gettempdir()) / "auto-mas-bettermas"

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
        """返回当前自动登录状态；密码明文永不离开 LSA。"""
        data = _status_payload()
        data["runtime"] = self._runtime_status()
        return {"code": 200, "status": "success", "data": data}

    @plugin_route("/catalog")
    async def catalog(self) -> dict[str, Any]:
        """设置页自动填充：已配置托管、常见脚本预设与运行中的游戏进程。"""
        try:
            data = await asyncio.to_thread(build_catalog)
        except Exception as exc:
            logger.exception("bettermas: 读取脚本 / 游戏进程目录失败")
            return {"code": 500, "status": "error", "message": str(exc)}
        return {"code": 200, "status": "success", "data": data}

    @plugin_route("/log_summary")
    async def log_summary_state(self) -> dict[str, Any]:
        """读取已收集的日志汇总（材料累计、来源与最近记录）。"""
        try:
            data = await asyncio.to_thread(self._log_summary_payload)
        except Exception as exc:
            logger.exception("bettermas: 读取日志汇总失败")
            return {"code": 500, "status": "error", "message": str(exc)}
        return {"code": 200, "status": "success", "data": data}

    @plugin_route("/log_summary/scan", methods=["POST"])
    async def log_summary_scan(self, request: Any) -> dict[str, Any]:
        """读取各软件最近几天的日志并汇总材料。"""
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
        """按游戏生成材料汇总图并通过 AUTO-MAS 已配置的通知渠道发送。"""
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
        """清空已收集的日志汇总记录。"""
        if not _verify_settings_request(request, self):
            return {"code": 403, "status": "error", "message": "无权清空日志汇总"}

        try:
            await asyncio.to_thread(log_summary.clear_store, self._data_dir())
            data = await asyncio.to_thread(self._log_summary_payload)
        except Exception as exc:
            logger.exception("bettermas: 清空日志汇总失败")
            return {"code": 500, "status": "error", "message": str(exc)}
        return {"code": 200, "status": "success", "data": data}

    # ── 活动日历：SRA 活动源同步 + 时效台账 + 未来 7 天时间线 ────────────────

    def _activity_settings(self) -> tuple[bool, bool, list[str], bool]:
        """当前活动日历配置：总开关、启动后自动同步开关、同步游戏、随通知附送。"""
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
        """同步所选游戏的活动并写入 data/bettermas/activity_calendar.json。

        ``manual=False`` 时若上次同步成功、没有失败游戏且已覆盖当前所选游戏，
        且距上次同步不足 30 分钟，直接返回缓存结果，不发起网络更新。
        """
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
        except RuntimeError:  # pragma: no cover - 没有运行中的事件循环
            self._activity_task = None
            logger.exception("bettermas: 启动活动日历自动同步失败")

    def _stop_activity_loop(self) -> None:
        task = self._activity_task
        self._activity_task = None
        if task is not None and not task.done():
            task.cancel()

    async def _activity_auto_tick(self) -> None:
        """AUTO-MAS / 插件启动后自动同步一次；首轮巡检即完成本次启动判定。

        启动时未开启自动同步或未选游戏也会标记判定完成，运行期再修改配置不会触发同步。
        """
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
        """只等待首次启动判定完成；之后运行期修改配置或手动操作不靠轮询触发同步。"""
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
        """读取活动日历：同步设置、同步状态、时效台账与未来 7 天时间线。"""
        try:
            data = await asyncio.to_thread(self._activity_view)
        except Exception as exc:
            logger.exception("bettermas: 读取活动日历失败")
            return {"code": 500, "status": "error", "message": str(exc)}
        return {"code": 200, "status": "success", "data": data}

    @plugin_route("/activity_calendar/cover")
    async def activity_calendar_cover(self, request: Any) -> Response:
        """返回同步时缓存的本地活动头图，避免第三方图床防盗链导致图片裂开。"""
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
        """立即同步所选游戏的活动并返回最新的活动日历视图。"""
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
        """按当前所选游戏生成未来 7 天活动提醒，并通过 AUTO-MAS 通知渠道发送。"""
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
            "data": _status_payload(),
        }

    @plugin_route("/verify", methods=["POST"])
    async def verify(self, request: Any) -> dict[str, Any]:
        """密码校验：校验表单里输入的密码，或校验当前已保存的密码；只读不改设置。"""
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

        result = _run_elevated_helper(payload)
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
        """以管理员权限打开随包附带的 BetterMas.exe。"""
        exe = _exe_path()
        if exe is None:
            return {
                "code": 404,
                "status": "error",
                "message": "未找到 BetterMas.exe，请重新安装插件",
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


__all__ = ["BetterMasPlugin"]
