"""Win32 环境探测与低风险修复封装（纯 ctypes，不依赖 pywin32 / comtypes）。

设计约定：
- 只做「读 + 低风险写」：改输入法、移动窗口、切前台、重置缩放、拉前台；
  不结束进程、不改注册表、不改系统默认设置。
- 所有公开函数都自行吞掉 Win32 异常并返回空值/None，单项失败不拖垮整份报告。
- DPI 查询在「每线程 PerMonitorV2 上下文」内进行，结束后恢复调用线程原上下文，
  不改变宿主进程的 DPI 感知级别。
"""

from __future__ import annotations

import ctypes
import os
import sys
import time
from ctypes import wintypes
from typing import Any

if sys.platform != "win32":  # pragma: no cover - 宿主仅 Windows
    raise RuntimeError("bettermas.winapi 仅在 Windows 上可用")

import winreg  # noqa: E402

IS_WINDOWS = True

u32 = ctypes.WinDLL("user32", use_last_error=True)
k32 = ctypes.WinDLL("kernel32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi")
shcore = ctypes.WinDLL("shcore")
version = ctypes.WinDLL("version")

# ── 常量 ────────────────────────────────────────────────────────────────────
GWL_STYLE = -16
GWL_EXSTYLE = -20
GW_OWNER = 4

WS_VISIBLE = 0x10000000
WS_MINIMIZE = 0x20000000
WS_POPUP = 0x80000000

WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000

SW_RESTORE = 9
WM_INPUTLANGCHANGEREQUEST = 0x0050
KLF_ACTIVATE = 0x00000001
HWND_BROADCAST = 0xFFFF
ENGLISH_KLID = "00000409"
TH32CS_SNAPPROCESS = 0x00000002
MAX_PATH = 260
ENUM_CURRENT_SETTINGS = -1
MDT_EFFECTIVE_DPI = 0
DWMWA_CLOAKED = 14
SM_CXSCREEN = 0
SM_CYSCREEN = 1
SM_REMOTESESSION = 0x1000
SWP_NOSIZE = 0x0001
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
MONITORINFOF_PRIMARY = 0x00000001
MONITOR_DEFAULTTONEAREST = 2

# 游戏窗口分辨率的窗口样式位
WS_CAPTION = 0x00C00000
WS_THICKFRAME = 0x00040000
WS_SYSMENU = 0x00080000
WS_MINIMIZEBOX = 0x00020000
WS_MAXIMIZEBOX = 0x00010000

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

# DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 == (HANDLE)-4
_DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4

# 常用输入语言（LANGID → 中文名）。
LANG_NAMES: dict[int, str] = {
    0x0409: "英语（美国）",
    0x0809: "英语（英国）",
    0x0C09: "英语（澳大利亚）",
    0x0804: "中文（简体，中国）",
    0x1004: "中文（简体，新加坡）",
    0x0404: "中文（繁体，中国台湾）",
    0x0C04: "中文（繁体，中国香港）",
    0x0411: "日语（日本）",
    0x0412: "韩语（韩国）",
    0x0407: "德语（德国）",
    0x040C: "法语（法国）",
    0x0419: "俄语（俄罗斯）",
    0x0410: "意大利语（意大利）",
    0x040A: "西班牙语（西班牙）",
    0x0416: "葡萄牙语（巴西）",
    0x0405: "捷克语",
    0x0415: "波兰语",
    0x041F: "土耳其语",
    0x041E: "泰语",
    0x0421: "印尼语",
    0x042A: "越南语",
}

# ── 结构体 ──────────────────────────────────────────────────────────────────


class MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
        ("szDevice", wintypes.WCHAR * 32),
    ]


class DEVMODEW(ctypes.Structure):
    _fields_ = [
        ("dmDeviceName", wintypes.WCHAR * 32),
        ("dmSpecVersion", wintypes.WORD),
        ("dmDriverVersion", wintypes.WORD),
        ("dmSize", wintypes.WORD),
        ("dmDriverExtra", wintypes.WORD),
        ("dmFields", wintypes.DWORD),
        ("dmPositionX", ctypes.c_long),
        ("dmPositionY", ctypes.c_long),
        ("dmDisplayOrientation", wintypes.DWORD),
        ("dmDisplayFixedOutput", wintypes.DWORD),
        ("dmColor", ctypes.c_short),
        ("dmDuplex", ctypes.c_short),
        ("dmYResolution", ctypes.c_short),
        ("dmTTOption", ctypes.c_short),
        ("dmCollate", ctypes.c_short),
        ("dmFormName", wintypes.WCHAR * 32),
        ("dmLogPixels", wintypes.WORD),
        ("dmBitsPerPel", wintypes.DWORD),
        ("dmPelsWidth", wintypes.DWORD),
        ("dmPelsHeight", wintypes.DWORD),
        ("dmDisplayFlags", wintypes.DWORD),
        ("dmDisplayFrequency", wintypes.DWORD),
        ("dmICMMethod", wintypes.DWORD),
        ("dmICMIntent", wintypes.DWORD),
        ("dmMediaType", wintypes.DWORD),
        ("dmDitherType", wintypes.DWORD),
        ("dmReserved1", wintypes.DWORD),
        ("dmReserved2", wintypes.DWORD),
        ("dmPanningWidth", wintypes.DWORD),
        ("dmPanningHeight", wintypes.DWORD),
    ]


class VS_FIXEDFILEINFO(ctypes.Structure):
    _fields_ = [
        ("dwSignature", wintypes.DWORD),
        ("dwStrucVersion", wintypes.DWORD),
        ("dwFileVersionMS", wintypes.DWORD),
        ("dwFileVersionLS", wintypes.DWORD),
        ("dwProductVersionMS", wintypes.DWORD),
        ("dwProductVersionLS", wintypes.DWORD),
        ("dwFileFlagsMask", wintypes.DWORD),
        ("dwFileFlags", wintypes.DWORD),
        ("dwFileOS", wintypes.DWORD),
        ("dwFileType", wintypes.DWORD),
        ("dwFileSubtype", wintypes.DWORD),
        ("dwFileDateMS", wintypes.DWORD),
        ("dwFileDateLS", wintypes.DWORD),
    ]


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * MAX_PATH),
    ]


WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
MONITORENUMPROC = ctypes.WINFUNCTYPE(
    wintypes.BOOL,
    wintypes.HANDLE,  # HMONITOR
    wintypes.HDC,
    ctypes.POINTER(wintypes.RECT),
    wintypes.LPARAM,
)

# ── 函数签名（64 位下句柄必须显式声明 restype，避免被截成 32 位） ────────────
u32.GetForegroundWindow.restype = wintypes.HWND
u32.GetWindow.restype = wintypes.HWND
u32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
u32.GetWindowLongW.restype = ctypes.c_long
u32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
u32.GetWindowTextLengthW.restype = ctypes.c_int
u32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
u32.GetWindowTextW.restype = ctypes.c_int
u32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
u32.GetClassNameW.restype = ctypes.c_int
u32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
u32.GetWindowThreadProcessId.restype = wintypes.DWORD
u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
u32.GetKeyboardLayout.restype = ctypes.c_void_p
u32.GetKeyboardLayout.argtypes = [wintypes.DWORD]
u32.GetKeyboardLayoutList.restype = ctypes.c_int
u32.GetKeyboardLayoutList.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)]
u32.LoadKeyboardLayoutW.restype = ctypes.c_void_p
u32.LoadKeyboardLayoutW.argtypes = [wintypes.LPCWSTR, wintypes.UINT]
u32.PostMessageW.restype = wintypes.BOOL
u32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
u32.IsWindowVisible.restype = wintypes.BOOL
u32.IsWindowVisible.argtypes = [wintypes.HWND]
u32.IsIconic.restype = wintypes.BOOL
u32.IsIconic.argtypes = [wintypes.HWND]
u32.GetWindowRect.restype = wintypes.BOOL
u32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
u32.SetWindowPos.restype = wintypes.BOOL
u32.SetWindowPos.argtypes = [
    wintypes.HWND,
    wintypes.HWND,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.UINT,
]
u32.IsWindow.restype = wintypes.BOOL
u32.IsWindow.argtypes = [wintypes.HWND]
u32.IsZoomed.restype = wintypes.BOOL
u32.IsZoomed.argtypes = [wintypes.HWND]
u32.GetClientRect.restype = wintypes.BOOL
u32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
u32.ClientToScreen.restype = wintypes.BOOL
u32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
u32.SetWindowLongW.restype = ctypes.c_long
u32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
u32.MonitorFromWindow.restype = wintypes.HANDLE
u32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
u32.ShowWindow.restype = wintypes.BOOL
u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
u32.SetForegroundWindow.restype = wintypes.BOOL
u32.SetForegroundWindow.argtypes = [wintypes.HWND]
u32.BringWindowToTop.restype = wintypes.BOOL
u32.BringWindowToTop.argtypes = [wintypes.HWND]
u32.AttachThreadInput.restype = wintypes.BOOL
u32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
u32.GetMonitorInfoW.restype = wintypes.BOOL
u32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MONITORINFOEXW)]
u32.EnumDisplaySettingsW.restype = wintypes.BOOL
u32.EnumDisplaySettingsW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(DEVMODEW)]
u32.GetSystemMetrics.restype = ctypes.c_int
u32.GetSystemMetrics.argtypes = [ctypes.c_int]
u32.GetDpiForSystem.restype = wintypes.UINT
u32.GetDpiForSystem.argtypes = []
k32.GetCurrentThreadId.restype = wintypes.DWORD
k32.GetCurrentThreadId.argtypes = []
k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
k32.Process32FirstW.restype = wintypes.BOOL
k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
k32.Process32NextW.restype = wintypes.BOOL
k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
k32.CloseHandle.restype = wintypes.BOOL
k32.CloseHandle.argtypes = [wintypes.HANDLE]
k32.OpenProcess.restype = wintypes.HANDLE
k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
k32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.LPWSTR,
    ctypes.POINTER(wintypes.DWORD),
]
dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long
dwmapi.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
shcore.GetDpiForMonitor.restype = ctypes.c_long
shcore.GetDpiForMonitor.argtypes = [
    wintypes.HANDLE,
    ctypes.c_int,
    ctypes.POINTER(wintypes.UINT),
    ctypes.POINTER(wintypes.UINT),
]
version.GetFileVersionInfoSizeW.restype = wintypes.DWORD
version.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
version.GetFileVersionInfoW.restype = wintypes.BOOL
version.GetFileVersionInfoW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
version.VerQueryValueW.restype = wintypes.BOOL
version.VerQueryValueW.argtypes = [
    ctypes.c_void_p,
    wintypes.LPCWSTR,
    ctypes.POINTER(ctypes.c_void_p),
    ctypes.POINTER(wintypes.UINT),
]

try:  # Windows 10 1607+ 才有；拿不到就在 _dpi_ctx 中降级
    u32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
    u32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
except AttributeError:  # pragma: no cover
    pass


# ── DPI 线程上下文 ──────────────────────────────────────────────────────────


class _DpiContext:
    """临时把当前线程切到 PerMonitorV2，退出时还原，避免污染宿主进程。"""

    def __enter__(self) -> "_DpiContext":
        self._prev: Any = None
        self._active = False
        try:
            setter = u32.SetThreadDpiAwarenessContext
            prev = setter(ctypes.c_void_p(_DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2))
            if prev:
                self._prev = prev
                self._active = True
        except Exception:
            self._active = False
        return self

    def __exit__(self, *exc: Any) -> None:
        if self._active:
            try:
                u32.SetThreadDpiAwarenessContext(ctypes.c_void_p(self._prev))
            except Exception:
                pass
            self._active = False


# ── 通用小工具 ──────────────────────────────────────────────────────────────


def _hkey(hwnd: Any) -> int:
    return int(hwnd or 0)


def window_text(hwnd: int) -> str:
    try:
        length = u32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(length + 2)
        u32.GetWindowTextW(hwnd, buf, length + 2)
        return buf.value
    except Exception:
        return ""


def class_name(hwnd: int) -> str:
    try:
        buf = ctypes.create_unicode_buffer(260)
        n = u32.GetClassNameW(hwnd, buf, 256)
        return buf.value[:n] if n else ""
    except Exception:
        return ""


def window_thread_pid(hwnd: int) -> tuple[int, int]:
    try:
        pid = wintypes.DWORD(0)
        tid = u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return int(tid or 0), int(pid.value)
    except Exception:
        return 0, 0


def is_cloaked(hwnd: int) -> bool:
    try:
        val = wintypes.DWORD(0)
        hr = dwmapi.DwmGetWindowAttribute(
            hwnd, DWMWA_CLOAKED, ctypes.byref(val), ctypes.sizeof(val)
        )
        return hr == 0 and val.value != 0
    except Exception:
        return False


def window_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    try:
        rect = wintypes.RECT()
        if not u32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return None
        return (rect.left, rect.top, rect.right, rect.bottom)
    except Exception:
        return None


def is_window(hwnd: int) -> bool:
    """句柄是否仍是有效窗口。"""
    try:
        return bool(hwnd) and bool(u32.IsWindow(int(hwnd)))
    except Exception:
        return False


def client_size(hwnd: int) -> tuple[int, int] | None:
    """窗口客户区尺寸（游戏实际渲染的像素尺寸）。"""
    try:
        rect = wintypes.RECT()
        if not u32.GetClientRect(int(hwnd), ctypes.byref(rect)):
            return None
        return (int(rect.right - rect.left), int(rect.bottom - rect.top))
    except Exception:
        return None


def _non_client_size(hwnd: int) -> tuple[int, int]:
    """窗口边框 + 标题栏占的宽高（外框尺寸 - 客户区尺寸）。"""
    outer = window_rect(hwnd)
    inner = client_size(hwnd)
    if not outer or not inner:
        return (16, 39)
    return (
        max(0, (outer[2] - outer[0]) - inner[0]),
        max(0, (outer[3] - outer[1]) - inner[1]),
    )


def _monitor_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    """窗口所在显示器的物理矩形（PerMonitorV2 线程上下文内测量）。"""
    try:
        with _DpiContext():
            monitor = u32.MonitorFromWindow(int(hwnd), MONITOR_DEFAULTTONEAREST)
            if not monitor:
                return None
            info = MONITORINFOEXW()
            info.cbSize = ctypes.sizeof(MONITORINFOEXW)
            if not u32.GetMonitorInfoW(monitor, ctypes.byref(info)):
                return None
            rc = info.rcMonitor
            return (int(rc.left), int(rc.top), int(rc.right), int(rc.bottom))
    except Exception:
        return None


def apply_window_resolution(
    hwnd: int, width: int, height: int, mode: str = "windowed"
) -> dict[str, Any]:
    """把指定窗口的客户区调整到 ``width×height``，返回可用于还原的窗口状态。

    - ``windowed``：保留标题栏与边框，客户区 ``width×height``，窗口在所在显示器居中；
    - ``borderless``：去掉标题栏与边框，客户区 ``width×height``；
    - ``fullscreen``：去掉标题栏与边框，铺满所在显示器。

    只改目标窗口，不碰系统缩放、不改 DPI、不动其它窗口。
    """

    result: dict[str, Any] = {
        "ok": False,
        "message": "",
        "hwnd": int(hwnd or 0),
        "mode": mode,
        "target": [int(width), int(height)],
        "rect": None,
        "style": None,
        "client": None,
    }
    if not hwnd or not is_window(hwnd):
        result["message"] = "游戏窗口不存在"
        return result
    outer = window_rect(hwnd)
    style = u32.GetWindowLongW(int(hwnd), GWL_STYLE) & 0xFFFFFFFF
    result["rect"] = list(outer) if outer else None
    result["style"] = int(style)
    try:
        if u32.IsIconic(hwnd) or u32.IsZoomed(hwnd):
            u32.ShowWindow(hwnd, SW_RESTORE)
            time.sleep(0.2)
        monitor = _monitor_rect(hwnd)
        full = mode in ("borderless", "fullscreen")
        if full:
            client_w = (monitor[2] - monitor[0]) if monitor else int(width)
            client_h = (monitor[3] - monitor[1]) if monitor else int(height)
            padding_w, padding_h = 0, 0
            if mode == "borderless":
                client_w, client_h = int(width), int(height)
            new_style = (style & ~(WS_CAPTION | WS_THICKFRAME)) & 0xFFFFFFFF
            if new_style != style:
                u32.SetWindowLongW(int(hwnd), GWL_STYLE, ctypes.c_long(new_style))
                time.sleep(0.1)
        else:
            client_w, client_h = int(width), int(height)
            padding_w, padding_h = _non_client_size(hwnd)
        out_w, out_h = client_w + padding_w, client_h + padding_h
        if monitor and mode == "fullscreen":
            x, y = monitor[0], monitor[1]
        elif monitor:
            x = monitor[0] + max(0, ((monitor[2] - monitor[0]) - out_w) // 2)
            y = monitor[1] + max(0, ((monitor[3] - monitor[1]) - out_h) // 2)
        else:
            x = outer[0] if outer else 0
            y = outer[1] if outer else 0
        u32.SetWindowPos(
            int(hwnd),
            0,
            int(x),
            int(y),
            int(out_w),
            int(out_h),
            SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
        )
        time.sleep(0.2)
        real = client_size(hwnd)
        result["client"] = list(real) if real else None
        result["ok"] = bool(real and abs(real[0] - client_w) <= 8 and abs(real[1] - client_h) <= 8)
        if result["ok"]:
            result["message"] = f"客户区调整为 {real[0]}×{real[1]}"
        else:
            result["message"] = (
                f"窗口已调整，但客户区实测 {real[0]}×{real[1]}" if real else "调整后读不到客户区尺寸"
            )
        return result
    except Exception as exc:  # pragma: no cover - Win32 兜底
        result["message"] = f"调整窗口失败：{exc}"
        return result


def restore_window_state(state: dict[str, Any] | None) -> dict[str, Any]:
    """按 :func:`apply_window_resolution` 返回的状态还原窗口样式与位置尺寸。"""

    if not isinstance(state, dict):
        return {"ok": False, "changed": False, "message": "没有可还原的窗口状态"}
    hwnd = int(state.get("hwnd") or 0)
    if not hwnd or not is_window(hwnd):
        return {"ok": True, "changed": False, "message": "游戏窗口已关闭，无需还原窗口"}
    try:
        style = state.get("style")
        if style is not None:
            u32.SetWindowLongW(hwnd, GWL_STYLE, ctypes.c_long(int(style) & 0xFFFFFFFF))
        rect = state.get("rect")
        if isinstance(rect, (list, tuple)) and len(rect) == 4:
            u32.SetWindowPos(
                hwnd,
                0,
                int(rect[0]),
                int(rect[1]),
                int(rect[2]) - int(rect[0]),
                int(rect[3]) - int(rect[1]),
                SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
            )
        time.sleep(0.15)
        return {"ok": True, "changed": True, "message": "已还原游戏窗口到任务前的尺寸"}
    except Exception as exc:  # pragma: no cover
        return {"ok": False, "changed": False, "message": f"还原游戏窗口失败：{exc}"}


# ── 显示器 / DPI ────────────────────────────────────────────────────────────


def _enum_monitors() -> list[dict[str, Any]]:
    """在 PerMonitorV2 线程上下文内枚举显示器与实际 DPI。"""
    hwnds: list[int] = []

    def _cb(hmon: Any, hdc: Any, rect: Any, lparam: Any) -> bool:
        try:
            info = MONITORINFOEXW()
            info.cbSize = ctypes.sizeof(MONITORINFOEXW)
            if not u32.GetMonitorInfoW(hmon, ctypes.byref(info)):
                return True
            dx, dy = wintypes.UINT(0), wintypes.UINT(0)
            dpi: int | None = None
            hr = shcore.GetDpiForMonitor(hmon, MDT_EFFECTIVE_DPI, ctypes.byref(dx), ctypes.byref(dy))
            if hr == 0 and dx.value:
                dpi = int(dx.value)
            if dpi is None:
                try:
                    sysdpi = int(u32.GetDpiForSystem())
                    dpi = sysdpi or None
                except Exception:
                    dpi = None
            hwnds.append(
                {
                    "device": info.szDevice,
                    "primary": bool(info.dwFlags & MONITORINFOF_PRIMARY),
                    "x": info.rcMonitor.left,
                    "y": info.rcMonitor.top,
                    "width": info.rcMonitor.right - info.rcMonitor.left,
                    "height": info.rcMonitor.bottom - info.rcMonitor.top,
                    "workX": info.rcWork.left,
                    "workY": info.rcWork.top,
                    "workWidth": info.rcWork.right - info.rcWork.left,
                    "workHeight": info.rcWork.bottom - info.rcWork.top,
                    "dpi": dpi,
                    "scalePercent": round(dpi / 96 * 100) if dpi else None,
                }
            )
        except Exception:
            pass
        return True

    try:
        with _DpiContext():
            cb = MONITORENUMPROC(_cb)
            u32.EnumDisplayMonitors(None, None, cb, 0)
            return hwnds
    except Exception:
        return []


def list_monitors() -> list[dict[str, Any]]:
    """返回所有活动显示器的几何信息与缩放比例（100 的整数倍，如 125/150）。"""
    return _enum_monitors()


def primary_display_settings() -> dict[str, Any] | None:
    """主显示器当前显示模式：分辨率、色深、刷新率。"""
    try:
        dm = DEVMODEW()
        dm.dmSize = ctypes.sizeof(DEVMODEW)
        if not u32.EnumDisplaySettingsW(None, ENUM_CURRENT_SETTINGS, ctypes.byref(dm)):
            return None
        return {
            "width": int(dm.dmPelsWidth),
            "height": int(dm.dmPelsHeight),
            "bitsPerPel": int(dm.dmBitsPerPel),
            "refreshHz": int(dm.dmDisplayFrequency),
            "orientation": int(dm.dmDisplayOrientation),
        }
    except Exception:
        return None


def open_display_settings() -> bool:
    """打开 Windows「设置 → 系统 → 显示」，由用户手动把缩放调回 100%。

    Windows 没有公开的「在线修改每显示器缩放」API（SetDpiForMonitor 并不存在），
    改缩放必须走系统设置；这里只负责把设置页拉起来，不代替用户做选择。
    """
    try:
        os.startfile("ms-settings:display")  # type: ignore[attr-defined]
        return True
    except Exception:
        return False


# ── 输入法 / 键盘布局 ────────────────────────────────────────────────────────


def language_name(lang_id: int) -> str:
    name = LANG_NAMES.get(lang_id)
    return name if name else f"未收录语言（0x{lang_id:04X}）"


def keyboard_layout_info(hkl: int | None) -> dict[str, Any] | None:
    """把 HKL 解析为 {hkl, langId, language, klid}。"""
    if not hkl:
        return None
    value = int(hkl) & 0xFFFFFFFF
    lang_id = value & 0xFFFF
    return {
        "hkl": f"0x{value:08X}",
        "langId": f"0x{lang_id:04X}",
        "language": language_name(lang_id),
        "isEnglishUS": lang_id == 0x0409,
    }


def preloaded_keyboards() -> list[dict[str, str]]:
    """读取 HKCU\\Keyboard Layout\\Preload 中已安装的键盘布局。"""
    out: list[dict[str, str]] = []
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Keyboard Layout\Preload")
    except OSError:
        return out
    try:
        index = 0
        while True:
            try:
                name, value, _ = winreg.EnumValue(key, index)
            except OSError:
                break
            index += 1
            klid = str(value).strip()
            lang_hex = klid[-4:] if len(klid) >= 4 else ""
            try:
                lang_id = int(lang_hex, 16)
            except ValueError:
                lang_id = 0
            out.append(
                {
                    "preloadId": str(name),
                    "klid": klid,
                    "language": language_name(lang_id) if lang_id else klid,
                }
            )
    finally:
        try:
            winreg.CloseKey(key)
        except OSError:
            pass
    return out


def input_method_override() -> str | None:
    """读取「替代默认输入法」覆盖项（HKCU\\Control Panel\\International\\User Profile）。"""
    try:
        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, r"Control Panel\International\User Profile"
        )
    except OSError:
        return None
    try:
        value, _ = winreg.QueryValueEx(key, "InputMethodOverride")
        text = str(value).strip()
        return text or None
    except OSError:
        return None
    finally:
        try:
            winreg.CloseKey(key)
        except OSError:
            pass


def switch_foreground_language(lang_id: int = 0x0409) -> dict[str, Any]:
    """给前台窗口投递 WM_INPUTLANGCHANGEREQUEST，切到指定语言的键盘布局。"""
    result: dict[str, Any] = {"ok": False, "message": "", "target": None, "hkl": None}
    try:
        hwnd = u32.GetForegroundWindow()
        if not hwnd:
            result["message"] = "当前没有前台窗口，无法切换输入法"
            return result
        result["target"] = {"hwnd": _hkey(hwnd), "title": window_text(hwnd), "class": class_name(hwnd)}
        klid = f"{lang_id:08X}"
        hkl = u32.LoadKeyboardLayoutW(klid, KLF_ACTIVATE)
        if not hkl:
            result["message"] = f"系统未安装键盘布局 {klid}，加载失败"
            return result
        result["hkl"] = f"0x{int(hkl) & 0xFFFFFFFF:08X}"
        posted = bool(u32.PostMessageW(hwnd, WM_INPUTLANGCHANGEREQUEST, 0, int(hkl)))
        result["ok"] = posted
        result["message"] = "已向前台窗口发送切换输入法请求" if posted else "投递切换消息失败"
        return result
    except Exception as exc:  # pragma: no cover
        result["message"] = f"切换输入法异常：{exc}"
        return result


def is_english_hkl(hkl: int | None) -> bool:
    """HKL 是否属于英语语系（主语言 ID == LANG_ENGLISH，如 0x0409 / 0x0809）。"""

    if not hkl:
        return False
    lang_id = int(hkl) & 0xFFFF
    return (lang_id & 0x03FF) == 0x09


def english_keyboard_layout() -> int | None:
    """加载（或取回已加载的）英语（美国）键盘布局 HKL；系统未安装时返回 None。"""

    try:
        hkl = u32.LoadKeyboardLayoutW(ENGLISH_KLID, KLF_ACTIVATE)
        return int(hkl) if hkl else None
    except Exception:
        return None


def foreground_layout() -> dict[str, Any] | None:
    """当前前台窗口的原始键盘布局 HKL 与解析信息（供任务期输入法锁定使用）。"""

    try:
        hwnd = u32.GetForegroundWindow()
        if not hwnd:
            return None
        tid, pid = window_thread_pid(hwnd)
        hkl = u32.GetKeyboardLayout(tid)
        info = keyboard_layout_info(int(hkl) if hkl else None)
        if info is None:
            return None
        return {
            "hwnd": _hkey(hwnd),
            "threadId": tid,
            "pid": pid,
            "title": window_text(hwnd),
            "className": class_name(hwnd),
            "hklRaw": int(hkl) & 0xFFFFFFFF,
            "layout": info,
        }
    except Exception:
        return None


def post_input_language(hwnd: int, hkl: int) -> bool:
    """向指定窗口投递 WM_INPUTLANGCHANGEREQUEST（目标 HKL 原值）。"""

    try:
        if not hwnd or not hkl:
            return False
        return bool(u32.PostMessageW(hwnd, WM_INPUTLANGCHANGEREQUEST, 0, int(hkl)))
    except Exception:
        return False


def broadcast_input_language(hkl: int) -> bool:
    """向所有顶层窗口广播 WM_INPUTLANGCHANGEREQUEST（任务期固定 / 结束还原输入法）。"""

    try:
        if not hkl:
            return False
        return bool(
            u32.PostMessageW(HWND_BROADCAST, WM_INPUTLANGCHANGEREQUEST, 0, int(hkl))
        )
    except Exception:
        return False


# ── 进程名查询（Toolhelp32，不依赖 psutil） ─────────────────────────────────


def list_process_names() -> list[str]:
    """枚举当前所有进程的 exe 文件名（含扩展名）。"""

    names: list[str] = []
    snapshot = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snapshot or snapshot == wintypes.HANDLE(-1).value:
        return names
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = k32.Process32FirstW(snapshot, ctypes.byref(entry))
        while ok:
            name = str(entry.szExeFile or "").strip()
            if name:
                names.append(name)
            ok = k32.Process32NextW(snapshot, ctypes.byref(entry))
    except Exception:
        pass
    finally:
        try:
            k32.CloseHandle(snapshot)
        except Exception:
            pass
    return names


def is_process_running(exe_name: str) -> bool:
    """指定 exe 文件名（可省略 .exe）的进程是否存在。"""

    target = str(exe_name or "").strip().lower()
    if not target:
        return False
    if not target.endswith(".exe"):
        target += ".exe"
    return any(name.lower() == target for name in list_process_names())


def process_ids(exe_name: str) -> list[int]:
    """按 exe 文件名（可省略 .exe）列出所有匹配的进程 PID。"""

    target = str(exe_name or "").strip().lower()
    if not target:
        return []
    if not target.endswith(".exe"):
        target += ".exe"
    pids: list[int] = []
    snapshot = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snapshot or snapshot == wintypes.HANDLE(-1).value:
        return pids
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = k32.Process32FirstW(snapshot, ctypes.byref(entry))
        while ok:
            name = str(entry.szExeFile or "").strip().lower()
            if name == target:
                pids.append(int(entry.th32ProcessID))
            ok = k32.Process32NextW(snapshot, ctypes.byref(entry))
    except Exception:
        pass
    finally:
        try:
            k32.CloseHandle(snapshot)
        except Exception:
            pass
    return pids


def process_exe_path(pid: int) -> str | None:
    """按 PID 取进程可执行文件完整路径（用于反查 Unity 注册表键）。"""

    if not pid:
        return None
    handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return None
    try:
        for size_limit in (MAX_PATH, 32768):
            size = wintypes.DWORD(size_limit)
            buf = ctypes.create_unicode_buffer(size_limit)
            if k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return buf.value or None
        return None
    except Exception:
        return None
    finally:
        try:
            k32.CloseHandle(handle)
        except Exception:
            pass


def find_process_windows(exe_name: str) -> list[dict[str, Any]]:
    """列出某个进程的所有可见顶层窗口，按面积从大到小排序（第一个通常是游戏主窗口）。"""

    pids = set(process_ids(exe_name))
    if not pids:
        return []
    out: list[dict[str, Any]] = []
    for win in list_windows():
        if int(win.get("pid") or 0) in pids:
            out.append(win)
    out.sort(key=lambda w: (w.get("width", 0) * w.get("height", 0), not w.get("minimized")), reverse=True)
    return out


# ── 窗口枚举 / 前台 / 窗口操作 ──────────────────────────────────────────────


def list_windows() -> list[dict[str, Any]]:
    """枚举可见、未最小化、未被 DWM 隐藏（cloaked）的顶层窗口及其归属进程。"""
    out: list[dict[str, Any]] = []
    raw: list[int] = []

    def _cb(hwnd: Any, lparam: Any) -> bool:
        try:
            raw.append(_hkey(hwnd))
        except Exception:
            pass
        return True

    try:
        cb = WNDENUMPROC(_cb)
        u32.EnumWindows(cb, 0)
    except Exception:
        return out

    for hwnd in raw:
        try:
            if not u32.IsWindowVisible(hwnd):
                continue
            if is_cloaked(hwnd):
                continue
            style = u32.GetWindowLongW(hwnd, GWL_STYLE) & 0xFFFFFFFF
            ex = u32.GetWindowLongW(hwnd, GWL_EXSTYLE) & 0xFFFFFFFF
            minimized = bool(style & WS_MINIMIZE)
            title = window_text(hwnd)
            if not title.strip():
                continue
            owner = _hkey(u32.GetWindow(hwnd, GW_OWNER))
            tid, pid = window_thread_pid(hwnd)
            rect = window_rect(hwnd)
            width = (rect[2] - rect[0]) if rect else 0
            height = (rect[3] - rect[1]) if rect else 0
            out.append(
                {
                    "hwnd": hwnd,
                    "pid": pid,
                    "threadId": tid,
                    "title": title,
                    "className": class_name(hwnd),
                    "minimized": minimized,
                    "ownerHwnd": owner,
                    "isPopup": bool(style & WS_POPUP),
                    "topmost": bool(ex & WS_EX_TOPMOST),
                    "toolWindow": bool(ex & WS_EX_TOOLWINDOW),
                    "appWindow": bool(ex & WS_EX_APPWINDOW),
                    "rect": list(rect) if rect else None,
                    "width": width,
                    "height": height,
                }
            )
        except Exception:
            continue
    return out


def foreground_window() -> dict[str, Any] | None:
    """当前前台窗口详情（进程名由调用方用 psutil 补齐）。"""
    try:
        hwnd = u32.GetForegroundWindow()
        if not hwnd:
            return None
        tid, pid = window_thread_pid(hwnd)
        hkl = u32.GetKeyboardLayout(tid)
        return {
            "hwnd": _hkey(hwnd),
            "pid": pid,
            "threadId": tid,
            "title": window_text(hwnd),
            "className": class_name(hwnd),
            "keyboardLayout": keyboard_layout_info(hkl),
        }
    except Exception:
        return None


def move_window_offscreen(hwnd: int) -> bool:
    """把一个弹窗窗口挪到屏幕外（-32000, -32000），不改变大小与 Z 序。"""
    try:
        ok = u32.SetWindowPos(
            hwnd, 0, -32000, -32000, 0, 0, SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE
        )
        return bool(ok)
    except Exception:
        return False


def bring_window_to_front(hwnd: int) -> bool:
    """把指定窗口切回前台（必要时先还原最小化）。"""
    try:
        if not hwnd:
            return False
        if u32.IsIconic(hwnd):
            u32.ShowWindow(hwnd, SW_RESTORE)
        if _hkey(u32.GetForegroundWindow()) == _hkey(hwnd):
            return True
        fg = u32.GetForegroundWindow()
        fg_tid = window_thread_pid(fg)[0] if fg else 0
        cur_tid = int(k32.GetCurrentThreadId())
        attached = False
        if fg_tid and fg_tid != cur_tid:
            attached = bool(u32.AttachThreadInput(cur_tid, fg_tid, True))
        try:
            u32.ShowWindow(hwnd, SW_RESTORE)
            u32.BringWindowToTop(hwnd)
            u32.SetForegroundWindow(hwnd)
        finally:
            if attached:
                u32.AttachThreadInput(cur_tid, fg_tid, False)
        return _hkey(u32.GetForegroundWindow()) == _hkey(hwnd)
    except Exception:
        return False


# ── 文件版本信息 ────────────────────────────────────────────────────────────


def _quad(ms: int, ls: int) -> str:
    return f"{(ms >> 16) & 0xFFFF}.{ms & 0xFFFF}.{(ls >> 16) & 0xFFFF}.{ls & 0xFFFF}"


def get_file_version(path: str) -> dict[str, Any] | None:
    """读取 PE 文件的文件版本 / 产品版本（VS_FIXEDFILEINFO + 字符串表）。"""
    try:
        if not path or not os.path.isfile(path):
            return None
        size = int(version.GetFileVersionInfoSizeW(path, None))
        if size <= 0:
            return {"path": path, "fileVersion": None, "productVersion": None, "error": "无可读版本资源"}
        buf = ctypes.create_string_buffer(size)
        if not version.GetFileVersionInfoW(path, 0, size, buf):
            return {"path": path, "fileVersion": None, "productVersion": None, "error": "读取版本资源失败"}
        out: dict[str, Any] = {
            "path": path,
            "fileVersion": None,
            "productVersion": None,
            "productName": None,
            "companyName": None,
        }
        ptr = ctypes.c_void_p()
        length = wintypes.UINT(0)
        if version.VerQueryValueW(buf, "\\", ctypes.byref(ptr), ctypes.byref(length)) and ptr.value:
            ffi = ctypes.cast(ptr, ctypes.POINTER(VS_FIXEDFILEINFO)).contents
            if ffi.dwSignature == 0xFEEF04BD:
                out["fileVersion"] = _quad(ffi.dwFileVersionMS, ffi.dwFileVersionLS)
                out["productVersion"] = _quad(ffi.dwProductVersionMS, ffi.dwProductVersionLS)
        # 字符串表（可选，固定信息拿不到时兜底）
        if version.VerQueryValueW(
            buf, r"\VarFileInfo\Translation", ctypes.byref(ptr), ctypes.byref(length)
        ) and ptr.value and length.value >= 4:
            words = ctypes.cast(ptr, ctypes.POINTER(wintypes.WORD * 2)).contents
            lang, codepage = int(words[0]), int(words[1])
            prefix = f"\\StringFileInfo\\{lang:04x}{codepage:04x}\\"
            for key, field in (
                ("FileVersion", "fileVersion"),
                ("ProductVersion", "productVersion"),
                ("ProductName", "productName"),
                ("CompanyName", "companyName"),
            ):
                sptr = ctypes.c_void_p()
                slen = wintypes.UINT(0)
                if (
                    version.VerQueryValueW(buf, prefix + key, ctypes.byref(sptr), ctypes.byref(slen))
                    and sptr.value
                    and slen.value
                ):
                    text = ctypes.wstring_at(sptr.value).split("\x00")[0].strip()
                    if text and (field not in ("fileVersion", "productVersion") or not out[field]):
                        out[field] = text
        return out
    except Exception as exc:  # pragma: no cover
        return {"path": path, "fileVersion": None, "productVersion": None, "error": str(exc)}


# ── 系统摘要 ────────────────────────────────────────────────────────────────


def system_summary() -> dict[str, Any]:
    """与显示/输入环境相关的系统摘要（用于快照留档）。"""
    info: dict[str, Any] = {}
    try:
        ver = sys.getwindowsversion()
        info["windows"] = {
            "major": int(ver.major),
            "minor": int(ver.minor),
            "build": int(ver.build),
            "servicePackMajor": int(ver.service_pack_major),
            "productType": int(ver.product_type),
        }
    except Exception:
        pass
    try:
        info["remoteSession"] = bool(u32.GetSystemMetrics(SM_REMOTESESSION))
        info["screenMetrics"] = {
            "width": int(u32.GetSystemMetrics(SM_CXSCREEN)),
            "height": int(u32.GetSystemMetrics(SM_CYSCREEN)),
        }
    except Exception:
        pass
    return info