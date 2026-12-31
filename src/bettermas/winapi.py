from __future__ import annotations

import ctypes
import sys
import time
from ctypes import wintypes
from typing import Any

if sys.platform != "win32":  # pragma: no cover
    raise RuntimeError("bettermas.winapi 仅在 Windows 上可用")

u32 = ctypes.WinDLL("user32", use_last_error=True)
k32 = ctypes.WinDLL("kernel32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi")
shcore = ctypes.WinDLL("shcore")

GWL_STYLE = -16
GWL_EXSTYLE = -20
GW_OWNER = 4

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
DWMWA_CLOAKED = 14
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
MONITOR_DEFAULTTONEAREST = 2

WS_CAPTION = 0x00C00000
WS_THICKFRAME = 0x00040000

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

_DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4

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

class MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
        ("szDevice", wintypes.WCHAR * 32),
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
u32.GetMonitorInfoW.restype = wintypes.BOOL
u32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MONITORINFOEXW)]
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

try:
    u32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
    u32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
except AttributeError:  # pragma: no cover
    pass

class _DpiContext:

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
    try:
        return bool(hwnd) and bool(u32.IsWindow(int(hwnd)))
    except Exception:
        return False

def client_size(hwnd: int) -> tuple[int, int] | None:
    try:
        rect = wintypes.RECT()
        if not u32.GetClientRect(int(hwnd), ctypes.byref(rect)):
            return None
        return (int(rect.right - rect.left), int(rect.bottom - rect.top))
    except Exception:
        return None

def _non_client_size(hwnd: int) -> tuple[int, int]:
    outer = window_rect(hwnd)
    inner = client_size(hwnd)
    if not outer or not inner:
        return (16, 39)
    return (
        max(0, (outer[2] - outer[0]) - inner[0]),
        max(0, (outer[3] - outer[1]) - inner[1]),
    )

def _monitor_rect(hwnd: int) -> tuple[int, int, int, int] | None:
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
    except Exception as exc:  # pragma: no cover
        result["message"] = f"调整窗口失败：{exc}"
        return result

def restore_window_state(state: dict[str, Any] | None) -> dict[str, Any]:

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

def language_name(lang_id: int) -> str:
    name = LANG_NAMES.get(lang_id)
    return name if name else f"未收录语言（0x{lang_id:04X}）"

def keyboard_layout_info(hkl: int | None) -> dict[str, Any] | None:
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

def is_english_hkl(hkl: int | None) -> bool:

    if not hkl:
        return False
    lang_id = int(hkl) & 0xFFFF
    return (lang_id & 0x03FF) == 0x09

def english_keyboard_layout() -> int | None:

    try:
        hkl = u32.LoadKeyboardLayoutW(ENGLISH_KLID, KLF_ACTIVATE)
        return int(hkl) if hkl else None
    except Exception:
        return None

def foreground_layout() -> dict[str, Any] | None:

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

    try:
        if not hwnd or not hkl:
            return False
        return bool(u32.PostMessageW(hwnd, WM_INPUTLANGCHANGEREQUEST, 0, int(hkl)))
    except Exception:
        return False

def broadcast_input_language(hkl: int) -> bool:

    try:
        if not hkl:
            return False
        return bool(
            u32.PostMessageW(HWND_BROADCAST, WM_INPUTLANGCHANGEREQUEST, 0, int(hkl))
        )
    except Exception:
        return False

def list_process_names() -> list[str]:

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

    target = str(exe_name or "").strip().lower()
    if not target:
        return False
    if not target.endswith(".exe"):
        target += ".exe"
    return any(name.lower() == target for name in list_process_names())

def process_ids(exe_name: str) -> list[int]:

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

    pids = set(process_ids(exe_name))
    if not pids:
        return []
    out: list[dict[str, Any]] = []
    for win in list_windows():
        if int(win.get("pid") or 0) in pids:
            out.append(win)
    out.sort(key=lambda w: (w.get("width", 0) * w.get("height", 0), not w.get("minimized")), reverse=True)
    return out

def list_windows() -> list[dict[str, Any]]:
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

