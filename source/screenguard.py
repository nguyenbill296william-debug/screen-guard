"""
Screen Guard
============
Watches a webcam and instantly hides your screen when someone walks up.

Everything is set from the app window and remembered between runs, so the
packaged ScreenGuard.exe never needs a terminal or an editor.

Settings and the log live in the packaged app's LocalState folder (Microsoft Store
/ MSIX) or %APPDATA%\\ScreenGuard (standalone).
"""

from __future__ import annotations

import ctypes
import json
import logging
import math
import os
import queue
import sys
import threading
import time
import tkinter as tk
from dataclasses import asdict, dataclass, field, fields
from logging.handlers import RotatingFileHandler
from tkinter import messagebox, ttk

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageTk

APP_NAME = "Screen Guard"
APP_ID = "ScreenGuard"
STARTUP_TASK_ID = "ScreenGuardStartup"
VERSION = "2.0.0"
IS_WINDOWS = sys.platform == "win32"

CAMERA_WARMUP = 2.0          # seconds to let a freshly opened camera settle its exposure
URL_ITEM = "Phone / IP camera (URL)…"


# ════════════════════════════════════════════════════════════════════
#  Paths & logging
# ════════════════════════════════════════════════════════════════════

_PACKAGE_FAMILY_NAME: str | None = None


def package_family_name() -> str:
    """Returns the MSIX Package Family Name when running packaged, else ''."""
    global _PACKAGE_FAMILY_NAME
    if _PACKAGE_FAMILY_NAME is not None:
        return _PACKAGE_FAMILY_NAME
    name = ""
    if IS_WINDOWS:
        try:
            k32 = ctypes.WinDLL("kernel32", use_last_error=False)
            fn = k32.GetCurrentPackageFamilyName
            fn.argtypes = [ctypes.POINTER(ctypes.c_uint32), ctypes.c_wchar_p]
            fn.restype = ctypes.c_long
            length = ctypes.c_uint32(0)
            if fn(ctypes.byref(length), None) == 122 and length.value > 0:  # ERROR_INSUFFICIENT_BUFFER
                buf = ctypes.create_unicode_buffer(length.value)
                if fn(ctypes.byref(length), buf) == 0:
                    name = buf.value
        except Exception:
            pass
    _PACKAGE_FAMILY_NAME = name
    return name


def is_packaged() -> bool:
    return bool(package_family_name())


def data_dir() -> str:
    pfn = package_family_name()
    if pfn:
        local = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        path = os.path.join(local, "Packages", pfn, "LocalState")
    else:
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
        path = os.path.join(base, APP_ID)
    os.makedirs(path, exist_ok=True)
    return path


def resource_path(name: str) -> str:
    candidates: list[str] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(os.path.join(meipass, name))
    here = os.path.dirname(os.path.abspath(__file__))
    candidates.append(os.path.join(here, name))
    candidates.append(os.path.join(here, "build", name))
    for path in candidates:
        if os.path.exists(path):
            return path
    return candidates[0]


log = logging.getLogger(APP_ID)


def setup_logging() -> None:
    log.setLevel(logging.INFO)
    try:
        handler = RotatingFileHandler(os.path.join(data_dir(), "screenguard.log"),
                                      maxBytes=512_000, backupCount=2, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(handler)
    except OSError:
        pass
    if sys.stderr is not None and not getattr(sys, "frozen", False):
        log.addHandler(logging.StreamHandler())


# ════════════════════════════════════════════════════════════════════
#  Settings
# ════════════════════════════════════════════════════════════════════

ACTIONS = {
    "alt_tab": "Switch to the previous window (Alt+Tab)",
    "app": "Bring up an app, whatever tab it's on (e.g. Chrome)",
    "window": "Bring up one specific window or tab (by its title)",
    "minimize": "Minimize all windows",
    "lock": "Lock the computer",
}


@dataclass
class Settings:
    camera_name: str = ""
    camera_index: int = 0
    camera_url: str = ""
    use_url: bool = False
    action: str = "alt_tab"
    target_window: str = ""
    target_app: str = ""          # e.g. "chrome.exe"
    target_app_name: str = ""     # e.g. "Google Chrome"
    zone: list = field(default_factory=lambda: [0.0, 0.0, 1.0, 1.0])
    trigger_percent: float = 2.0
    pixel_threshold: int = 25
    learn_rate: float = 0.05
    arm_delay: float = 3.0
    quiet_to_rearm: float = 1.0
    rearm_timeout: float = 8.0
    cooldown: float = 2.0
    hotkey_hide: str = "Ctrl+Alt+H"
    hotkey_pause: str = "Ctrl+Alt+P"
    start_with_windows: bool = False
    guard_on_open: bool = False
    tray_hint_shown: bool = False

    @staticmethod
    def path() -> str:
        return os.path.join(data_dir(), "settings.json")

    @classmethod
    def load(cls) -> tuple["Settings", bool]:
        """Returns (settings, first_run)."""
        s = cls()
        try:
            with open(cls.path(), encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise ValueError("not an object")
        except FileNotFoundError:
            return s, True
        except (OSError, ValueError) as e:
            log.warning("Settings unreadable, using defaults: %s", e)
            return s, True
        for fld in fields(cls):
            if fld.name not in data:
                continue
            default, val = getattr(s, fld.name), data[fld.name]
            try:
                if isinstance(default, bool):
                    val = bool(val)
                elif isinstance(default, int):
                    val = int(val)
                elif isinstance(default, float):
                    val = float(val)
                elif isinstance(default, str):
                    val = str(val)
                elif isinstance(default, list):
                    val = [min(1.0, max(0.0, float(v))) for v in val]
                    if len(val) != 4 or val[2] - val[0] < 0.02 or val[3] - val[1] < 0.02:
                        raise ValueError("bad zone")
                setattr(s, fld.name, val)
            except (TypeError, ValueError):
                pass
        if s.action not in ACTIONS:
            s.action = "alt_tab"
        return s, False

    def save(self) -> None:
        tmp = self.path() + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(asdict(self), f, indent=2)
            os.replace(tmp, self.path())
        except OSError as e:
            log.warning("Could not save settings: %s", e)


# ════════════════════════════════════════════════════════════════════
#  Windows helpers (keyboard, windows, startup, theme, single instance)
# ════════════════════════════════════════════════════════════════════

if IS_WINDOWS:
    import winreg
    from ctypes import wintypes as wt

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    dwmapi = ctypes.WinDLL("dwmapi")

    def _proto(dll, name, restype, *argtypes):
        fn = getattr(dll, name)
        fn.restype, fn.argtypes = restype, list(argtypes)
        return fn

    HWND = wt.HWND
    WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, HWND, wt.LPARAM)
    _proto(user32, "keybd_event", None, wt.BYTE, wt.BYTE, wt.DWORD, ctypes.c_size_t)
    _proto(user32, "MapVirtualKeyW", wt.UINT, wt.UINT, wt.UINT)
    _proto(user32, "GetAsyncKeyState", ctypes.c_short, ctypes.c_int)
    _proto(user32, "EnumWindows", wt.BOOL, WNDENUMPROC, wt.LPARAM)
    _proto(user32, "IsWindowVisible", wt.BOOL, HWND)
    _proto(user32, "IsIconic", wt.BOOL, HWND)
    _proto(user32, "GetWindow", HWND, HWND, wt.UINT)
    _proto(user32, "GetWindowTextLengthW", ctypes.c_int, HWND)
    _proto(user32, "GetWindowTextW", ctypes.c_int, HWND, wt.LPWSTR, ctypes.c_int)
    _proto(user32, "GetWindowThreadProcessId", wt.DWORD, HWND, ctypes.POINTER(wt.DWORD))
    _proto(user32, "ShowWindow", wt.BOOL, HWND, ctypes.c_int)
    _proto(user32, "BringWindowToTop", wt.BOOL, HWND)
    _proto(user32, "SetForegroundWindow", wt.BOOL, HWND)
    _proto(user32, "GetForegroundWindow", HWND)
    _proto(user32, "AttachThreadInput", wt.BOOL, wt.DWORD, wt.DWORD, wt.BOOL)
    _proto(user32, "LockWorkStation", wt.BOOL)
    _proto(user32, "GetParent", HWND, HWND)
    _proto(user32, "RegisterHotKey", wt.BOOL, HWND, ctypes.c_int, wt.UINT, wt.UINT)
    _proto(user32, "UnregisterHotKey", wt.BOOL, HWND, ctypes.c_int)
    _proto(user32, "GetMessageW", wt.BOOL, ctypes.POINTER(wt.MSG), HWND, wt.UINT, wt.UINT)
    _proto(user32, "PeekMessageW", wt.BOOL, ctypes.POINTER(wt.MSG), HWND, wt.UINT, wt.UINT, wt.UINT)
    _proto(user32, "PostThreadMessageW", wt.BOOL, wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM)
    _GetWindowLong = getattr(user32, "GetWindowLongPtrW", None) or user32.GetWindowLongW
    _GetWindowLong.restype, _GetWindowLong.argtypes = ctypes.c_ssize_t, [HWND, ctypes.c_int]
    _proto(kernel32, "GetCurrentThreadId", wt.DWORD)
    _proto(kernel32, "OpenProcess", wt.HANDLE, wt.DWORD, wt.BOOL, wt.DWORD)
    _proto(kernel32, "CloseHandle", wt.BOOL, wt.HANDLE)
    _proto(kernel32, "QueryFullProcessImageNameW", wt.BOOL, wt.HANDLE, wt.DWORD, wt.LPWSTR,
           ctypes.POINTER(wt.DWORD))
    versiondll = ctypes.WinDLL("version")
    _proto(versiondll, "GetFileVersionInfoSizeW", wt.DWORD, wt.LPCWSTR, ctypes.c_void_p)
    _proto(versiondll, "GetFileVersionInfoW", wt.BOOL, wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.c_void_p)
    _proto(versiondll, "VerQueryValueW", wt.BOOL, ctypes.c_void_p, wt.LPCWSTR,
           ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wt.UINT))
    _proto(kernel32, "CreateMutexW", wt.HANDLE, ctypes.c_void_p, wt.BOOL, wt.LPCWSTR)
    _proto(kernel32, "CreateEventW", wt.HANDLE, ctypes.c_void_p, wt.BOOL, wt.BOOL, wt.LPCWSTR)
    _proto(kernel32, "SetEvent", wt.BOOL, wt.HANDLE)
    _proto(kernel32, "WaitForSingleObject", wt.DWORD, wt.HANDLE, wt.DWORD)
    _proto(dwmapi, "DwmGetWindowAttribute", ctypes.c_long, HWND, wt.DWORD, ctypes.c_void_p, wt.DWORD)
    _proto(dwmapi, "DwmSetWindowAttribute", ctypes.c_long, HWND, wt.DWORD, ctypes.c_void_p, wt.DWORD)

VK_SHIFT, VK_CONTROL, VK_MENU, VK_TAB, VK_LWIN, VK_RWIN = 0x10, 0x11, 0x12, 0x09, 0x5B, 0x5C
MODIFIER_VKS = {0x10, 0x11, 0x12, 0x5B, 0x5C, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5}
_KEYUP, _EXTENDED = 0x0002, 0x0001


def _key(vk: int, up: bool = False) -> None:
    flags = (_KEYUP if up else 0) | (_EXTENDED if vk in (VK_LWIN, VK_RWIN) else 0)
    user32.keybd_event(vk, user32.MapVirtualKeyW(vk, 0) & 0xFF, flags, 0)


def release_modifiers() -> None:
    """Let go of any Ctrl/Alt/Shift/Win the user is physically holding (e.g. while
    pressing a shortcut), otherwise our simulated keys would combine with them."""
    held = [vk for vk in (VK_CONTROL, VK_MENU, VK_SHIFT, VK_LWIN, VK_RWIN)
            if user32.GetAsyncKeyState(vk) & 0x8000]
    if not held:
        return
    _key(0xE8)           # unassigned key: stops a lone Alt/Win release opening menus
    _key(0xE8, up=True)
    for vk in held:
        _key(vk, up=True)


def do_alt_tab() -> None:
    release_modifiers()
    _key(VK_MENU)
    _key(VK_TAB)
    _key(VK_TAB, up=True)
    _key(VK_MENU, up=True)


def do_minimize_all() -> None:
    release_modifiers()
    _key(VK_LWIN)
    _key(ord("M"))
    _key(ord("M"), up=True)
    _key(VK_LWIN, up=True)


_exe_cache: dict = {}
_name_cache: dict = {}


def process_path(pid: int) -> str:
    if pid in _exe_cache:
        return _exe_cache[pid]
    path = ""
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if handle:
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = wt.DWORD(1024)
            if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                path = buf.value
        finally:
            kernel32.CloseHandle(handle)
    if len(_exe_cache) > 500:
        _exe_cache.clear()
    _exe_cache[pid] = path
    return path


def app_display_name(path: str) -> str:
    """'C:\\…\\chrome.exe' -> 'Google Chrome' (from the program's own description)."""
    if path in _name_cache:
        return _name_cache[path]
    stem = os.path.splitext(os.path.basename(path))[0]
    name = stem[:1].upper() + stem[1:]
    try:
        size = versiondll.GetFileVersionInfoSizeW(path, None)
        if size:
            data = ctypes.create_string_buffer(size)
            if versiondll.GetFileVersionInfoW(path, 0, size, data):
                ptr, length = ctypes.c_void_p(), wt.UINT()
                langs = []
                if versiondll.VerQueryValueW(data, "\\VarFileInfo\\Translation", ctypes.byref(ptr),
                                             ctypes.byref(length)) and length.value >= 4:
                    arr = ctypes.cast(ptr, ctypes.POINTER(ctypes.c_ushort))
                    langs.append(f"{arr[0]:04x}{arr[1]:04x}")
                langs += ["040904b0", "040904e4", "000004b0"]
                for lang in langs:
                    if versiondll.VerQueryValueW(data, f"\\StringFileInfo\\{lang}\\FileDescription",
                                                 ctypes.byref(ptr), ctypes.byref(length)) and length.value > 1:
                        desc = ctypes.wstring_at(ptr, length.value - 1).strip()
                        if desc:
                            name = desc
                            break
    except Exception:
        pass
    _name_cache[path] = name
    return name


def list_windows_full() -> list[tuple[int, str, str]]:
    """Visible, real application windows (what you'd see in Alt+Tab), most recently
    used first: (hwnd, title, program path)."""
    if not IS_WINDOWS:
        return []
    found: list[tuple[int, str, str]] = []
    own_pid = os.getpid()

    def callback(hwnd, _lparam):
        try:
            if not user32.IsWindowVisible(hwnd) or user32.GetWindow(hwnd, 4):  # GW_OWNER
                return True
            ex = _GetWindowLong(hwnd, -20)  # GWL_EXSTYLE
            if ex & 0x80 and not ex & 0x40000:  # tool window, not app window
                return True
            cloaked = ctypes.c_int(0)
            dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), 4)
            if cloaked.value:
                return True
            n = user32.GetWindowTextLengthW(hwnd)
            if n <= 0:
                return True
            pid = wt.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value == own_pid:
                return True
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            title = buf.value.strip()
            if title and title != "Program Manager":
                found.append((hwnd, title, process_path(pid.value)))
        except Exception:
            pass
        return True

    user32.EnumWindows(WNDENUMPROC(callback), 0)
    return found


def list_windows() -> list[tuple[int, str]]:
    return [(h, t) for h, t, _ in list_windows_full()]


_SKIP_APPS = {"applicationframehost.exe", "textinputhost.exe", "shellexperiencehost.exe",
              "searchhost.exe", "startmenuexperiencehost.exe", "lockapp.exe"}


def list_apps() -> list[tuple[str, str]]:
    """Programs that have a window open: [(exe name, display name)], most recent first."""
    apps: dict[str, str] = {}
    for _h, _t, path in list_windows_full():
        exe = os.path.basename(path).lower()
        if exe and exe not in apps and exe not in _SKIP_APPS:
            apps[exe] = app_display_name(path)
    return list(apps.items())


def find_app_window(exe: str):
    """The app's most recently used window (whatever tab it is showing)."""
    exe = (exe or "").lower()
    if not exe:
        return None
    for hwnd, title, path in list_windows_full():
        if os.path.basename(path).lower() == exe:
            return hwnd, title
    return None


def find_window(query: str):
    query = (query or "").strip().lower()
    if not query:
        return None
    windows = list_windows()
    for hwnd, title in windows:
        if title.lower() == query:
            return hwnd, title
    for hwnd, title in windows:
        if query in title.lower():
            return hwnd, title
    return None


def activate_window(hwnd) -> bool:
    release_modifiers()
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    me = kernel32.GetCurrentThreadId()
    fg = user32.GetForegroundWindow()
    fg_thread = user32.GetWindowThreadProcessId(fg, None) if fg else 0
    attached = bool(fg_thread and fg_thread != me and user32.AttachThreadInput(me, fg_thread, True))
    try:
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    finally:
        if attached:
            user32.AttachThreadInput(me, fg_thread, False)
    if user32.GetForegroundWindow() != hwnd:
        _key(VK_MENU)                       # Windows lets a window take focus right after a key press
        user32.SetForegroundWindow(hwnd)
        _key(VK_MENU, up=True)
    return user32.GetForegroundWindow() == hwnd


def perform_action(s: Settings) -> str:
    """Hide the screen. Returns a short description of what happened."""
    if not IS_WINDOWS:
        log.info("(not Windows) would perform %s", s.action)
        return s.action
    if s.action == "alt_tab":
        do_alt_tab()
        return "switched window"
    if s.action == "app":
        match = find_app_window(s.target_app)
        if match and activate_window(match[0]):
            return f"showed {s.target_app_name or s.target_app}"
        do_minimize_all()
        return f"{s.target_app_name or 'app'} not open – minimized all"
    if s.action == "window":
        match = find_window(s.target_window)
        if match and activate_window(match[0]):
            return f"showed “{match[1]}”"
        do_minimize_all()
        return "target window not found – minimized all"
    if s.action == "lock":
        user32.LockWorkStation()
        return "locked the computer"
    do_minimize_all()
    return "minimized all windows"


RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"

_STARTUP_TASK_STATES = {
    0: "disabled",
    1: "disabled_by_user",
    2: "enabled",
    3: "disabled_by_policy",
    4: "enabled",  # EnabledByPolicy
}


def launch_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --background'
    pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    exe = pythonw if os.path.exists(pythonw) else sys.executable
    return f'"{exe}" "{os.path.abspath(__file__)}" --background'


def _winrt_startup_task(task_id: str, action: str) -> str:
    """Query or toggle an MSIX StartupTask using Windows' built-in combase.dll."""
    from ctypes import POINTER, WINFUNCTYPE, byref, c_int, c_int32, c_long, c_uint32, c_void_p, c_wchar_p
    from comtypes import GUID

    combase = ctypes.WinDLL("combase")
    combase.RoInitialize.argtypes = [c_int]
    combase.RoInitialize.restype = c_long
    combase.RoUninitialize.argtypes = []
    combase.RoUninitialize.restype = None
    combase.WindowsCreateString.argtypes = [c_wchar_p, c_uint32, POINTER(c_void_p)]
    combase.WindowsCreateString.restype = c_long
    combase.WindowsDeleteString.argtypes = [c_void_p]
    combase.WindowsDeleteString.restype = c_long
    combase.RoGetActivationFactory.argtypes = [c_void_p, POINTER(GUID), POINTER(c_void_p)]
    combase.RoGetActivationFactory.restype = c_long

    def vcall(obj, index, *args, argtypes=(), restype=c_long):
        vtbl = ctypes.cast(obj, POINTER(POINTER(c_void_p)))[0]
        return WINFUNCTYPE(restype, c_void_p, *argtypes)(vtbl[index])(obj, *args)

    def release(ptr):
        if ptr and ptr.value:
            vcall(ptr, 2, restype=c_uint32)
            ptr.value = None

    def make_hstring(text: str) -> c_void_p:
        hs = c_void_p()
        hr = combase.WindowsCreateString(text, len(text), byref(hs))
        if hr < 0:
            raise OSError(f"WindowsCreateString failed: {hr:#x}")
        return hs

    iid_statics = GUID("{EE5B60BD-A148-41A7-B26E-E8B88A1E62F8}")  # IStartupTaskStatics
    iid_async_info = GUID("{00000036-0000-0000-C000-000000000046}")  # IAsyncInfo

    def wait_async(op: c_void_p, out_var, out_ctype) -> bool:
        info = c_void_p()
        if vcall(op, 0, byref(iid_async_info), byref(info), argtypes=(c_void_p, c_void_p)) < 0:
            return False
        try:
            status = c_int32(0)
            deadline = time.monotonic() + 5.0
            while True:
                if vcall(info, 7, byref(status), argtypes=(c_void_p,)) < 0:  # get_Status
                    return False
                if status.value != 0:  # 0=Started, 1=Completed, 2=Canceled, 3=Error
                    break
                if time.monotonic() > deadline:
                    return False
                time.sleep(0.01)
            if status.value != 1:
                return False
            return vcall(op, 8, byref(out_var), argtypes=(out_ctype,)) >= 0  # GetResults
        finally:
            try:
                vcall(info, 10)  # Close
            except Exception:
                pass
            release(info)

    hr_init = combase.RoInitialize(0)  # RO_INIT_SINGLETHREADED
    need_uninit = hr_init in (0, 1)
    factory, op_get, task, op_req = c_void_p(), c_void_p(), c_void_p(), c_void_p()
    hs_class = hs_task = None
    try:
        hs_class = make_hstring("Windows.ApplicationModel.StartupTask")
        if combase.RoGetActivationFactory(hs_class, byref(iid_statics), byref(factory)) < 0 or not factory.value:
            return "error"
        hs_task = make_hstring(task_id)
        if vcall(factory, 7, hs_task, byref(op_get), argtypes=(c_void_p, c_void_p)) < 0 or not op_get.value:
            return "error"
        if not wait_async(op_get, task, c_void_p) or not task.value:
            return "error"

        if action == "state":
            st = c_int32(-1)
            if vcall(task, 8, byref(st), argtypes=(c_void_p,)) < 0:  # get_State
                return "error"
            return _STARTUP_TASK_STATES.get(st.value, "unknown")

        if action == "disable":
            if vcall(task, 7) < 0:  # Disable
                return "error"
            return "disabled"

        if action == "enable":
            if vcall(task, 6, byref(op_req), argtypes=(c_void_p,)) < 0 or not op_req.value:  # RequestEnableAsync
                return "error"
            st = c_int32(-1)
            if not wait_async(op_req, st, c_void_p):
                return "error"
            return _STARTUP_TASK_STATES.get(st.value, "unknown")

        return "error"
    finally:
        release(op_req)
        release(task)
        release(op_get)
        release(factory)
        if hs_task and hs_task.value:
            combase.WindowsDeleteString(hs_task)
        if hs_class and hs_class.value:
            combase.WindowsDeleteString(hs_class)
        if need_uninit:
            combase.RoUninitialize()


def get_startup_state() -> str:
    if not IS_WINDOWS:
        return "disabled"
    if is_packaged():
        try:
            return _winrt_startup_task(STARTUP_TASK_ID, "state")
        except Exception as e:
            log.warning("Could not query MSIX startup state: %s", e)
            return "unknown"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_QUERY_VALUE) as k:
            winreg.QueryValueEx(k, APP_ID)
            return "enabled"
    except FileNotFoundError:
        return "disabled"
    except OSError:
        return "unknown"


def set_startup_detail(enabled: bool) -> tuple[bool, str]:
    if not IS_WINDOWS:
        return False, "unsupported"
    if is_packaged():
        try:
            state = _winrt_startup_task(STARTUP_TASK_ID, "enable" if enabled else "disable")
            ok = (state == "enabled") if enabled else (state == "disabled")
            return ok, state
        except Exception as e:
            log.warning("Could not change MSIX startup setting: %s", e)
            return False, "error"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            if enabled:
                winreg.SetValueEx(k, APP_ID, 0, winreg.REG_SZ, launch_command())
            else:
                try:
                    winreg.DeleteValue(k, APP_ID)
                except FileNotFoundError:
                    pass
        return True, ("enabled" if enabled else "disabled")
    except OSError as e:
        log.warning("Could not change startup setting: %s", e)
        return False, "error"


def set_startup(enabled: bool) -> bool:
    return set_startup_detail(enabled)[0]


def system_uses_dark_theme() -> bool:
    if not IS_WINDOWS:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return winreg.QueryValueEx(k, "AppsUseLightTheme")[0] == 0
    except OSError:
        return False


def style_title_bar(window: tk.Misc, dark: bool) -> None:
    if not IS_WINDOWS:
        return
    try:
        window.update_idletasks()
        hwnd = user32.GetParent(window.winfo_id())
        value = ctypes.c_int(1 if dark else 0)
        for attr in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE (new, old)
            if dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(value), 4) == 0:
                break
    except Exception:
        pass


class SingleInstance:
    """Only one copy runs. Starting it again just brings the window back."""

    def __init__(self):
        self.mutex = kernel32.CreateMutexW(None, False, "Local\\ScreenGuard.SingleInstance")
        self.already_running = ctypes.get_last_error() == 183  # ERROR_ALREADY_EXISTS
        self.event = kernel32.CreateEventW(None, False, False, "Local\\ScreenGuard.Show")

    def wake_other(self) -> None:
        if self.event:
            kernel32.SetEvent(self.event)

    def listen(self, callback) -> None:
        def run():
            while True:
                if kernel32.WaitForSingleObject(self.event, 0xFFFFFFFF) == 0:
                    callback()
                else:
                    time.sleep(1)
        if self.event:
            threading.Thread(target=run, daemon=True, name="instance").start()


# ════════════════════════════════════════════════════════════════════
#  Global shortcuts
# ════════════════════════════════════════════════════════════════════

MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x8, 0x4000
WM_HOTKEY, WM_QUIT = 0x0312, 0x0012

_VK_NAMES = {0x08: "Backspace", 0x09: "Tab", 0x0D: "Enter", 0x13: "Pause", 0x20: "Space",
             0x21: "PageUp", 0x22: "PageDown", 0x23: "End", 0x24: "Home", 0x25: "Left",
             0x26: "Up", 0x27: "Right", 0x28: "Down", 0x2D: "Insert", 0x2E: "Delete",
             0x91: "ScrollLock", 0xBA: ";", 0xBB: "=", 0xBC: ",", 0xBD: "-", 0xBE: ".",
             0xBF: "/", 0xC0: "`", 0xDB: "[", 0xDC: "\\", 0xDD: "]", 0xDE: "'"}
_VK_NAMES.update({0x30 + i: str(i) for i in range(10)})
_VK_NAMES.update({0x60 + i: f"Num{i}" for i in range(10)})
_VK_NAMES.update({0x41 + i: chr(0x41 + i) for i in range(26)})
_VK_NAMES.update({0x70 + i: f"F{i + 1}" for i in range(24)})
_NAME_VK = {name.lower(): vk for vk, name in _VK_NAMES.items()}
_MOD_NAMES = ((MOD_CONTROL, "Ctrl"), (MOD_ALT, "Alt"), (MOD_SHIFT, "Shift"), (MOD_WIN, "Win"))


def format_hotkey(mods: int, vk: int) -> str:
    parts = [name for bit, name in _MOD_NAMES if mods & bit]
    parts.append(_VK_NAMES.get(vk, f"Key{vk}"))
    return "+".join(parts)


def parse_hotkey(text: str):
    if not text:
        return None
    mods, vk = 0, None
    for part in text.split("+"):
        p = part.strip().lower()
        if p in ("ctrl", "control"):
            mods |= MOD_CONTROL
        elif p == "alt":
            mods |= MOD_ALT
        elif p == "shift":
            mods |= MOD_SHIFT
        elif p == "win":
            mods |= MOD_WIN
        elif p in _NAME_VK:
            vk = _NAME_VK[p]
        elif p.startswith("key") and p[3:].isdigit():
            vk = int(p[3:])
        else:
            return None
    return (mods, vk) if vk else None


def held_modifiers() -> int:
    if not IS_WINDOWS:
        return 0
    mods = 0
    for vk, bit in ((VK_CONTROL, MOD_CONTROL), (VK_MENU, MOD_ALT), (VK_SHIFT, MOD_SHIFT),
                    (VK_LWIN, MOD_WIN), (VK_RWIN, MOD_WIN)):
        if user32.GetAsyncKeyState(vk) & 0x8000:
            mods |= bit
    return mods


class HotkeyListener:
    """Registers system-wide shortcuts on a background thread."""

    def __init__(self, on_hotkey):
        self.on_hotkey = on_hotkey
        self._thread = None
        self._tid = 0

    def start(self, bindings: dict[str, str]) -> list[str]:
        """bindings: name -> 'Ctrl+Alt+H'. Returns names that could not be registered."""
        self.stop()
        if not IS_WINDOWS:
            return []
        failed: list[str] = []
        ready = threading.Event()

        def run():
            self._tid = kernel32.GetCurrentThreadId()
            msg = wt.MSG()
            user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)  # create the message queue
            ids = {}
            for i, (name, text) in enumerate(bindings.items(), start=1):
                hk = parse_hotkey(text)
                if not hk:
                    continue
                if user32.RegisterHotKey(None, i, hk[0] | MOD_NOREPEAT, hk[1]):
                    ids[i] = name
                else:
                    failed.append(name)
            ready.set()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY and msg.wParam in ids:
                    self.on_hotkey(ids[msg.wParam])
            for i in ids:
                user32.UnregisterHotKey(None, i)

        self._thread = threading.Thread(target=run, daemon=True, name="hotkeys")
        self._thread.start()
        ready.wait(2)
        return failed

    def stop(self) -> None:
        if self._thread and self._thread.is_alive():
            user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
            self._thread.join(1)
        self._thread = None


# ════════════════════════════════════════════════════════════════════
#  Cameras
# ════════════════════════════════════════════════════════════════════

_COM_TYPES = None


def _dshow_camera_names() -> list[str]:
    """Camera names in DirectShow order (same order OpenCV uses for numbers)."""
    global _COM_TYPES
    import comtypes
    import comtypes.client
    comtypes.client.gen_dir = None  # never write generated wrappers into read-only install dirs
    from ctypes import POINTER, c_int, c_ulong, c_void_p
    from comtypes import COMMETHOD, GUID, HRESULT, IUnknown
    from comtypes.persist import IPropertyBag

    if _COM_TYPES is None:
        class IMoniker(IUnknown):
            _iid_ = GUID("{0000000F-0000-0000-C000-000000000046}")
            _methods_ = [
                COMMETHOD([], HRESULT, "GetClassID", (["in"], c_void_p, "p")),
                COMMETHOD([], HRESULT, "IsDirty"),
                COMMETHOD([], HRESULT, "Load", (["in"], c_void_p, "p")),
                COMMETHOD([], HRESULT, "Save", (["in"], c_void_p, "p"), (["in"], c_int, "c")),
                COMMETHOD([], HRESULT, "GetSizeMax", (["in"], c_void_p, "p")),
                COMMETHOD([], HRESULT, "BindToObject", (["in"], c_void_p, "a"), (["in"], c_void_p, "b"),
                          (["in"], c_void_p, "c"), (["in"], c_void_p, "d")),
                COMMETHOD([], HRESULT, "BindToStorage", (["in"], c_void_p, "pbc"),
                          (["in"], c_void_p, "pmkToLeft"), (["in"], POINTER(GUID), "riid"),
                          (["out"], POINTER(POINTER(IUnknown)), "ppvObj")),
            ]

        class IEnumMoniker(IUnknown):
            _iid_ = GUID("{00000102-0000-0000-C000-000000000046}")
            _methods_ = [
                COMMETHOD([], HRESULT, "Next", (["in"], c_ulong, "celt"),
                          (["out"], POINTER(POINTER(IMoniker)), "rgelt"),
                          (["out"], POINTER(c_ulong), "pceltFetched")),
            ]

        class ICreateDevEnum(IUnknown):
            _iid_ = GUID("{29840822-5B84-11D0-BD3B-00A0C911CE86}")
            _methods_ = [
                COMMETHOD([], HRESULT, "CreateClassEnumerator", (["in"], POINTER(GUID), "clsid"),
                          (["out"], POINTER(POINTER(IEnumMoniker)), "ppEnum"), (["in"], c_int, "flags")),
            ]

        _COM_TYPES = (ICreateDevEnum, IPropertyBag)

    ICreateDevEnum, IPropertyBag = _COM_TYPES
    try:
        comtypes.CoInitialize()
    except OSError:
        pass
    dev_enum = comtypes.client.CreateObject(GUID("{62BE5D10-60EB-11D0-BD3B-00A0C911CE86}"),
                                            interface=ICreateDevEnum)
    enum = dev_enum.CreateClassEnumerator(GUID("{860BB310-5D01-11D0-BD3B-00A0C911CE86}"), 0)
    names: list[str] = []
    if not enum:
        return names
    while len(names) < 32:
        moniker, fetched = enum.Next(1)
        if not fetched:
            break
        try:
            bag = moniker.BindToStorage(None, None, IPropertyBag._iid_).QueryInterface(IPropertyBag)
            names.append(str(bag.Read("FriendlyName", pErrorLog=None)))
        except Exception:
            names.append(f"Camera {len(names) + 1}")
    return names


def _mf_camera_names() -> list[str]:
    """Camera names in Media Foundation order (the order OpenCV's MSMF backend uses).
    Some virtual cameras only exist here, or only work here."""
    from ctypes import POINTER, WINFUNCTYPE, byref, c_uint32, c_void_p, c_wchar_p
    from comtypes import GUID

    mfplat = ctypes.WinDLL("mfplat")
    mf = ctypes.WinDLL("mf")
    ole32 = ctypes.WinDLL("ole32")

    def vcall(obj, index, *args, argtypes=()):
        vtbl = ctypes.cast(obj, POINTER(POINTER(c_void_p)))[0]
        return WINFUNCTYPE(ctypes.c_long, c_void_p, *argtypes)(vtbl[index])(obj, *args)

    source_type = GUID("{C60AC5FE-252A-478F-A0EF-BC8FA5F7CAD3}")
    vidcap = GUID("{8AC3587A-4AE7-42D8-99E0-0A6013EEF90F}")
    friendly = GUID("{60D0E559-52F8-4FA2-BBCE-ACDB34A8EC01}")

    ole32.CoInitializeEx(None, 0)
    if mfplat.MFStartup(0x00020070, 0) < 0:
        return []
    names: list[str] = []
    try:
        attrs = c_void_p()
        if mfplat.MFCreateAttributes(byref(attrs), 1) < 0:
            return []
        try:
            vcall(attrs, 24, byref(source_type), byref(vidcap), argtypes=(c_void_p, c_void_p))  # SetGUID
            devices, count = POINTER(c_void_p)(), c_uint32()
            if mf.MFEnumDeviceSources(attrs, byref(devices), byref(count)) < 0:
                return []
            for i in range(count.value):
                act = devices[i]
                text, length = c_wchar_p(), c_uint32()
                if vcall(act, 13, byref(friendly), byref(text), byref(length),
                         argtypes=(c_void_p, c_void_p, c_void_p)) >= 0 and text.value:  # GetAllocatedString
                    names.append(text.value)
                    ole32.CoTaskMemFree(text)
                else:
                    names.append(f"Camera {i + 1}")
                vcall(act, 2)  # Release
            ole32.CoTaskMemFree(devices)
        finally:
            vcall(attrs, 2)
    finally:
        mfplat.MFShutdown()
    return names


def _safe(fn) -> list[str]:
    try:
        return fn()
    except Exception:
        log.exception("Camera listing via %s failed", fn.__name__)
        return []


def list_camera_names() -> list[str]:
    """All cameras Windows knows about (DirectShow order first, then any extra
    cameras only Media Foundation can see)."""
    if not IS_WINDOWS:
        return []
    dshow = _safe(_dshow_camera_names)
    mf = _safe(_mf_camera_names)
    names = list(dshow)
    for n in mf:
        if mf.count(n) > names.count(n):
            names.append(n)
    return names


def _read_first_frame(cap, timeout: float) -> bool:
    """Virtual cameras can take a moment before the first picture arrives."""
    deadline = time.time() + timeout
    while True:
        ok, frame = cap.read()
        if ok and frame is not None and frame.size:
            return True
        if time.time() > deadline:
            return False
        time.sleep(0.1)


def _try_backend(index: int, backend: int, label: str, report: list[str]):
    started = time.time()
    cap = cv2.VideoCapture(index, backend)
    if not cap.isOpened():
        report.append(f"{label} #{index}: won't open")
        cap.release()
        return None
    if not _read_first_frame(cap, 4.0):
        report.append(f"{label} #{index}: opens but sends no picture")
        cap.release()
        return None
    w, h = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    if w * h > 800 * 600:
        # Big frames waste CPU; ask for 640x480 but undo it if the camera dislikes that.
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
        if not _read_first_frame(cap, 2.0):
            cap.release()
            cap = cv2.VideoCapture(index, backend)
            if not (cap.isOpened() and _read_first_frame(cap, 4.0)):
                report.append(f"{label} #{index}: stopped after resize")
                cap.release()
                return None
        w, h = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    report.append(f"{label} #{index}: OK {w}x{h} in {time.time() - started:.1f}s")
    return cap


_last_report: dict = {}


def open_camera(source):
    """source: a stream URL, or ("cam", name, fallback_index).
    Returns an opened VideoCapture or None."""
    report: list[str] = []
    cap = None
    if isinstance(source, str):
        cap = cv2.VideoCapture(source)
        if cap.isOpened() and _read_first_frame(cap, 6.0):
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            report.append("stream OK")
        else:
            cap.release()
            cap = None
            report.append("stream: no picture")
    else:
        _, name, fallback = source if isinstance(source, tuple) else ("cam", "", int(source))
        attempts = []
        if IS_WINDOWS:
            dshow = _safe(_dshow_camera_names)
            mf = _safe(_mf_camera_names)
            # Same camera, but each Windows camera system numbers them its own way.
            ds_i = dshow.index(name) if name in dshow else (None if name else fallback)
            mf_i = mf.index(name) if name in mf else (None if name else fallback)
            if name and ds_i is None and mf_i is None:
                ds_i = mf_i = fallback
            if ds_i is not None:
                attempts.append((ds_i, cv2.CAP_DSHOW, "DirectShow"))
            if mf_i is not None:
                attempts.append((mf_i, cv2.CAP_MSMF, "MediaFoundation"))
        else:
            attempts.append((fallback, cv2.CAP_ANY, "default"))
        for index, backend, label in attempts:
            cap = _try_backend(index, backend, label, report)
            if cap is not None:
                break
    summary = "; ".join(report)
    key = source if not isinstance(source, list) else tuple(source)
    if cap is not None or _last_report.get(key) != summary:
        _last_report[key] = summary
        log.info("Open %r -> %s", source, summary or "no attempts")
    return cap


# ════════════════════════════════════════════════════════════════════
#  Motion detection engine (runs on its own thread)
# ════════════════════════════════════════════════════════════════════

def zone_pixels(zone, w: int, h: int) -> tuple[int, int, int, int]:
    x1, y1 = int(zone[0] * w), int(zone[1] * h)
    x2, y2 = max(x1 + 2, int(zone[2] * w)), max(y1 + 2, int(zone[3] * h))
    return x1, y1, min(x2, w), min(y2, h)


class Engine(threading.Thread):
    def __init__(self, settings: Settings, events: queue.Queue, opener=open_camera, action=perform_action):
        super().__init__(daemon=True, name="engine")
        self.s = settings
        self.events = events
        self.opener = opener
        self.action = action
        self._lock = threading.Lock()
        self._source = None
        self._source_gen = 0
        self._stop_evt = threading.Event()
        self._wake = threading.Event()
        self._reset_bg = False
        self.guarding = False
        self.guard_ready_at = 0.0
        self.state = "starting"      # starting | none | connecting | ok | failed | lost
        self._view = None

    # ---- called from the UI thread ----
    def set_source(self, source) -> None:
        with self._lock:
            self._source = source
            self._source_gen += 1
        self._wake.set()

    def set_guarding(self, on: bool) -> None:
        if on and not self.guarding:
            self.guard_ready_at = time.time() + max(0.0, self.s.arm_delay)
        self.guarding = on

    def reset_background(self) -> None:
        self._reset_bg = True

    def view(self):
        with self._lock:
            return self._view

    def stop(self) -> None:
        self._stop_evt.set()
        self._wake.set()

    # ---- thread ----
    def _set_state(self, state: str) -> None:
        if state != self.state:
            self.state = state
            if state != "ok":
                with self._lock:
                    self._view = None
            self.events.put(("camera", state))

    def _sleep(self, seconds: float) -> None:
        self._wake.wait(seconds)
        self._wake.clear()

    def run(self) -> None:
        while not self._stop_evt.is_set():
            with self._lock:
                source, gen = self._source, self._source_gen
            if source is None:
                self._set_state("none")
                self._sleep(0.5)
                continue
            if self.state not in ("failed", "lost") or self._source_gen != getattr(self, "_failed_gen", None):
                self._set_state("connecting")   # (quiet retries keep showing the problem)
            try:
                cap = self.opener(source)
            except Exception:
                log.exception("Opening camera %r failed", source)
                cap = None
            if cap is None:
                if self.state != "failed":
                    log.info("Camera %r unavailable (will keep retrying)", source)
                self._set_state("failed")
                self._failed_gen = gen
                if self._source_gen == gen:
                    self._sleep(3)
                continue
            log.info("Camera %r opened", source)
            self._set_state("ok")
            try:
                reason = self._capture_loop(cap, gen)
            except Exception:
                log.exception("Camera loop crashed")
                reason = "lost"
            finally:
                cap.release()
            if reason == "lost":
                log.info("Camera %r lost", source)
                self._set_state("lost")
                self._sleep(2)

    def _capture_loop(self, cap, gen: int) -> str:
        s = self.s
        started = time.time()
        background = None
        failed_reads = 0
        frames, fps, fps_timer = 0, 0.0, time.time()
        armed, quiet_since, last_trigger, settling = False, None, 0.0, True
        was_guarding = False
        prev_raw, frozen_since, frozen = None, None, False

        while not self._stop_evt.is_set():
            if self._source_gen != gen:
                return "changed"
            ok, frame = cap.read()
            if not ok or frame is None:
                failed_reads += 1
                if failed_reads > 30:
                    return "lost"
                time.sleep(0.05)
                continue
            failed_reads = 0
            t_frame = time.perf_counter()
            now = time.time()

            frames += 1
            if now - fps_timer >= 1:
                fps, frames, fps_timer = frames / (now - fps_timer), 0, now

            h0, w0 = frame.shape[:2]
            small = cv2.resize(frame, (320, max(1, round(320 * h0 / w0))), interpolation=cv2.INTER_AREA)
            raw = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
            gray = cv2.GaussianBlur(raw, (21, 21), 0)

            # A real camera always has a little noise; identical frames for 5 s = frozen feed.
            if prev_raw is not None and prev_raw.shape == raw.shape and not cv2.absdiff(raw, prev_raw).any():
                frozen_since = frozen_since or now
                is_frozen = now - frozen_since > 5
            else:
                frozen_since, is_frozen = None, False
            if is_frozen != frozen:
                frozen = is_frozen
                log.info("Camera feed %s", "frozen" if frozen else "moving again")
            prev_raw = raw

            h, w = gray.shape
            x1, y1, x2, y2 = zone_pixels(s.zone, w, h)
            zone = gray[y1:y2, x1:x2]

            camera_ready = now - started > CAMERA_WARMUP
            if self._reset_bg:
                background, self._reset_bg = None, False
            if background is None or background.shape != zone.shape or not camera_ready:
                # (while the camera settles its exposure, keep re-learning the empty scene)
                background = zone.astype(np.float32)
                mask = np.zeros_like(zone)
                percent = 0.0
            else:
                diff = cv2.absdiff(zone, cv2.convertScaleAbs(background))
                _, mask = cv2.threshold(diff, s.pixel_threshold, 255, cv2.THRESH_BINARY)
                percent = cv2.countNonZero(mask) * 100.0 / mask.size
                cv2.accumulateWeighted(zone, background, s.learn_rate)

            motion = camera_ready and percent >= s.trigger_percent

            guarding = self.guarding
            if guarding and not was_guarding:
                # Start disarmed: arm only once the area has been still for a moment,
                # so leftovers of your own movement don't fire straight away.
                armed, quiet_since, settling = False, None, True
            was_guarding = guarding
            ready = guarding and camera_ready and now >= self.guard_ready_at

            # Re-arming. Alt+Tab is a toggle, so wait for the scene to calm down first,
            # otherwise the next bit of motion would flip you straight back.
            # One person walking in = one hide: re-arm once the area is calm again.
            # Alt+Tab is a toggle, so it must wait for calm (or the safety timeout);
            # the other actions re-fire after the timeout if motion goes on.
            if ready and not armed:
                if not motion:
                    quiet_since = quiet_since or now
                    if now - quiet_since >= s.quiet_to_rearm and now - last_trigger >= min(s.cooldown, 1.0):
                        armed, settling = True, False
                else:
                    quiet_since = None
                if not settling:
                    limit = s.rearm_timeout if s.action == "alt_tab" else max(s.cooldown, s.rearm_timeout)
                    if now - last_trigger >= limit:
                        armed = True

            if motion and armed and ready:
                armed, quiet_since, last_trigger = False, None, now
                try:
                    what = self.action(s)
                except Exception:
                    log.exception("Action failed")
                    what = "action failed"
                ms = (time.perf_counter() - t_frame) * 1000
                log.info("Triggered at %.1f%% motion: %s (%.0f ms)", percent, what, ms)
                self.events.put(("triggered", percent, ms, what))

            if not guarding:
                phase = "off"
            elif not ready:
                phase = "starting"
            elif armed:
                phase = "armed"
            else:
                phase = "waiting"

            with self._lock:
                self._view = {
                    "small": small, "mask": mask, "zone": (x1, y1, x2, y2), "percent": percent,
                    "motion": motion, "fps": fps, "phase": phase, "frozen": frozen,
                    "countdown": max(0.0, self.guard_ready_at - now),
                }
        return "stop"


# ════════════════════════════════════════════════════════════════════
#  Logo / tray icon
# ════════════════════════════════════════════════════════════════════

BRAND = (37, 99, 235)
BRAND_OFF = (120, 124, 132)


def draw_logo(size: int, color=BRAND) -> Image.Image:
    S = 512
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    cx, top, shoulder_y, side_x, mid_y, bottom = S / 2, 0.06 * S, 0.17 * S, 0.86 * S, 0.50 * S, 0.95 * S
    right = [(cx, top)]
    for i in range(11):  # gently curved top edge
        t = i / 10
        right.append((cx + (side_x - cx) * t, top + (shoulder_y - top) * (t ** 0.6)))
    for i in range(1, 25):  # side curving down to the point
        t = i / 24
        x = (1 - t) ** 2 * side_x + 2 * (1 - t) * t * side_x + t ** 2 * cx
        y = (1 - t) ** 2 * mid_y + 2 * (1 - t) * t * (0.80 * S) + t ** 2 * bottom
        right.append((x, y))
    right.insert(len(right) - 24, (side_x, mid_y))
    left = [(S - x, y) for x, y in reversed(right)]
    d.polygon(right + left, fill=color + (255,))
    # eye
    ecx, ecy, hw, hh = cx, 0.47 * S, 0.25 * S, 0.135 * S
    upper = [(ecx + hw * u, ecy - hh * (1 - u * u)) for u in np.linspace(-1, 1, 40)]
    lower = [(ecx + hw * u, ecy + hh * (1 - u * u)) for u in np.linspace(1, -1, 40)]
    d.polygon(upper + lower, fill=(255, 255, 255, 255))
    r = 0.085 * S
    d.ellipse((ecx - r, ecy - r, ecx + r, ecy + r), fill=color + (255,))
    r2 = 0.03 * S
    d.ellipse((ecx + 0.02 * S - r2, ecy - 0.03 * S - r2, ecx + 0.02 * S + r2, ecy - 0.03 * S + r2),
              fill=(255, 255, 255, 255))
    return img.resize((size, size), Image.LANCZOS)


class Tray:
    def __init__(self, app: "App"):
        import pystray
        self.app = app
        self.images = {True: draw_logo(64, BRAND), False: draw_logo(64, BRAND_OFF)}
        post = app.post
        menu = pystray.Menu(
            pystray.MenuItem("Open Screen Guard", lambda: post("show"), default=True),
            pystray.MenuItem("Guarding", lambda: post("toggle"), checked=lambda item: app.engine.guarding),
            pystray.MenuItem("Hide screen now", lambda: post("hide_now_tray")),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit Screen Guard", lambda: post("quit")),
        )
        self.icon = pystray.Icon(APP_ID, self.images[False], APP_NAME, menu)
        self._guarding = False
        self._title = APP_NAME
        threading.Thread(target=self._run, daemon=True, name="tray").start()

    def _run(self):
        try:
            self.icon.run()
        except Exception:
            log.exception("Tray icon failed")

    def update(self, guarding: bool, status: str) -> None:
        try:
            if guarding != self._guarding:
                self._guarding = guarding
                self.icon.icon = self.images[guarding]
                self.icon.update_menu()
            title = f"{APP_NAME} – {status}"[:120]
            if title != self._title:
                self._title = title
                self.icon.title = title
        except Exception:
            pass

    def notify(self, message: str, title: str = APP_NAME) -> None:
        try:
            self.icon.notify(message, title)
        except Exception:
            pass

    def stop(self) -> None:
        try:
            self.icon.stop()
        except Exception:
            pass


# ════════════════════════════════════════════════════════════════════
#  User interface
# ════════════════════════════════════════════════════════════════════

TRIGGER_MIN, TRIGGER_MAX = 0.3, 25.0


def slider_to_trigger(v: float) -> float:
    return TRIGGER_MIN * (TRIGGER_MAX / TRIGGER_MIN) ** (v / 100)


def trigger_to_slider(p: float) -> float:
    p = min(TRIGGER_MAX, max(TRIGGER_MIN, p))
    return 100 * math.log(p / TRIGGER_MIN) / math.log(TRIGGER_MAX / TRIGGER_MIN)


COLORS = {
    "green": "#16a34a", "amber": "#d97706", "red": "#dc2626", "grey": "#8a8f98",
}


class App:
    def __init__(self, root: tk.Tk, settings: Settings, first_run: bool, background: bool,
                 instance: "SingleInstance | None"):
        self.root = root
        self.s = settings
        self.first_run = first_run
        self.events: queue.Queue = queue.Queue()
        self.engine = Engine(settings, self.events)
        self.hotkeys = HotkeyListener(self._on_hotkey)
        self.dark = system_uses_dark_theme()
        self.scale = max(1.0, root.winfo_fpixels("1i") / 96)
        self.cam_names: list[str] = []
        self.cam_items: list[str] = []
        self._save_job = None
        self._drag = None
        self._photo = None
        self._photo_size = None
        self._last_view = None
        self._trigger_count = 0
        self._last_status = None
        self._error_shown = False
        self._quitting = False
        self._outage_notified = False
        self._waiting_for = None
        self._current_source = "unset"

        try:
            import sv_ttk
            sv_ttk.set_theme("dark" if self.dark else "light")
        except Exception:
            log.exception("Theme unavailable")
        self.canvas_bg = "#1b1b1b" if self.dark else "#dcdcdc"
        self.muted = "#9aa0a6" if self.dark else "#5f6368"

        if IS_WINDOWS and is_packaged():
            st = get_startup_state()
            if st in ("enabled", "disabled", "disabled_by_user", "disabled_by_policy"):
                self.s.start_with_windows = (st == "enabled")

        root.title(APP_NAME)
        root.protocol("WM_DELETE_WINDOW", self.hide_to_tray)
        root.report_callback_exception = self._on_tk_error
        self._set_icon()
        self._build()

        self.engine.start()
        self.refresh_cameras(initial=True)
        self.apply_hotkeys()
        self.tray = Tray(self)
        if instance:
            instance.listen(lambda: self.post("show"))
        if self.s.start_with_windows and not is_packaged():
            set_startup(True)  # keeps the path right if an unpackaged .exe was moved
        if background or self.s.guard_on_open:
            self.set_guarding(True)

        root.update_idletasks()
        w, h = root.winfo_reqwidth(), root.winfo_reqheight()
        root.resizable(False, False)
        x = (root.winfo_screenwidth() - w) // 2
        y = max(0, (root.winfo_screenheight() - h) // 3)
        root.geometry(f"+{x}+{y}")
        if not background:
            self.show_window()
        log.info("Screen Guard %s started (background=%s, packaged=%s)", VERSION, background, is_packaged())
        root.after(50, self._poll)
        root.after(40, self._render)
        root.after(3000, self._watch_cameras)

    # ─────────────────────────── building the window ───────────────────────────

    def _set_icon(self):
        try:
            ico = resource_path("screenguard.ico")
            if IS_WINDOWS and os.path.exists(ico):
                self.root.iconbitmap(default=ico)
            self._icon_photo = ImageTk.PhotoImage(draw_logo(64))
            self.root.iconphoto(True, self._icon_photo)
        except Exception:
            pass

    def px(self, v: float) -> int:
        return int(round(v * self.scale))

    def _build(self):
        root = self.root
        outer = ttk.Frame(root, padding=self.px(16))
        outer.pack(fill="both", expand=True)

        # Header
        header = ttk.Frame(outer)
        header.pack(fill="x", pady=(0, self.px(12)))
        self._logo_small = ImageTk.PhotoImage(draw_logo(self.px(30)))
        ttk.Label(header, image=self._logo_small).pack(side="left")
        ttk.Label(header, text=APP_NAME, font=("Segoe UI Semibold", 16)).pack(side="left", padx=(self.px(8), 0))
        self.status_label = tk.Label(header, text="", font=("Segoe UI Semibold", 11), padx=self.px(12),
                                     pady=self.px(3), fg="white", bg=COLORS["grey"])
        self.status_label.pack(side="right")

        body = ttk.Frame(outer)
        body.pack(fill="both", expand=True)

        # ---- left: live picture ----
        left = ttk.Frame(body)
        left.pack(side="left", fill="y", anchor="n")
        self.cw = self.px(480)
        self.ch = self.px(360)
        self.canvas = tk.Canvas(left, width=self.cw, height=self.ch, bg=self.canvas_bg,
                                highlightthickness=0, cursor="crosshair")
        self.canvas.pack()
        self.canvas_img = self.canvas.create_image(0, 0, anchor="nw")
        self.zone_rect = self.canvas.create_rectangle(0, 0, 0, 0, outline="#22c55e", width=2)
        self.canvas_msg = self.canvas.create_text(self.cw // 2, self.ch // 2, text="Starting camera…",
                                                  fill="#e5e7eb" if self.dark else "#374151",
                                                  font=("Segoe UI", 11), justify="center", width=self.cw - 40)
        self.canvas.bind("<ButtonPress-1>", self._zone_press)
        self.canvas.bind("<B1-Motion>", self._zone_drag)
        self.canvas.bind("<ButtonRelease-1>", self._zone_release)
        self.canvas.bind("<Double-Button-1>", self._zone_reset)

        self.meter = tk.Canvas(left, width=self.cw, height=self.px(10), highlightthickness=0, bg=self.canvas_bg)
        self.meter.pack(pady=(self.px(8), 0))
        self.meter_fill = self.meter.create_rectangle(0, 0, 0, self.px(10), fill="#22c55e", width=0)
        self.meter_mark = self.meter.create_line(0, 0, 0, self.px(10), fill="#f87171", width=2)

        info = ttk.Frame(left)
        info.pack(fill="x", pady=(self.px(4), 0))
        self.motion_label = ttk.Label(info, text="Motion –", font=("Segoe UI", 9))
        self.motion_label.pack(side="left")
        self.fps_label = ttk.Label(info, text="", font=("Segoe UI", 9), foreground=self.muted)
        self.fps_label.pack(side="right")

        hint = ("Welcome! 1) Pick your camera.  2) Drag a box around the area to watch, e.g. your door.  "
                "3) Press Start guarding." if self.first_run else
                "Drag on the picture to choose the area to watch. Double-click to watch everything.")
        ttk.Label(left, text=hint, wraplength=self.cw, foreground=self.muted, font=("Segoe UI", 9),
                  justify="left").pack(fill="x", pady=(self.px(6), 0))
        self.last_label = ttk.Label(left, text="", font=("Segoe UI", 9))
        self.last_label.pack(fill="x", pady=(self.px(2), 0))

        # ---- right: controls ----
        right = ttk.Frame(body, width=self.px(360))
        right.pack(side="left", fill="both", expand=True, padx=(self.px(16), 0))

        self.guard_btn = ttk.Button(right, text="Start guarding", style="Accent.TButton",
                                    command=lambda: self.set_guarding(not self.engine.guarding))
        self.guard_btn.pack(fill="x", ipady=self.px(6))
        self.guard_sub = ttk.Label(right, text="", foreground=self.muted, font=("Segoe UI", 9))
        self.guard_sub.pack(fill="x", pady=(self.px(4), self.px(10)))

        nb = ttk.Notebook(right)
        nb.pack(fill="both", expand=True)
        self._build_camera_tab(nb)
        self._build_action_tab(nb)
        self._build_general_tab(nb)
        self._update_guard_button()

    def _section(self, parent, title: str) -> ttk.Frame:
        ttk.Label(parent, text=title, font=("Segoe UI Semibold", 10)).pack(anchor="w", pady=(self.px(10), self.px(4)))
        f = ttk.Frame(parent)
        f.pack(fill="x")
        return f

    def _build_camera_tab(self, nb):
        tab = ttk.Frame(nb, padding=(self.px(12), self.px(2), self.px(12), self.px(12)))
        nb.add(tab, text="Camera")

        row = self._section(tab, "Camera")
        self.cam_var = tk.StringVar()
        self.cam_combo = ttk.Combobox(row, textvariable=self.cam_var, state="readonly")
        self.cam_combo.pack(side="left", fill="x", expand=True)
        self.cam_combo.bind("<<ComboboxSelected>>", lambda e: self._camera_chosen())
        ttk.Button(row, text="⟳", width=3, command=self.refresh_cameras).pack(side="left", padx=(self.px(6), 0))

        self.url_frame = ttk.Frame(tab)
        self.url_var = tk.StringVar(value=self.s.camera_url)
        url_row = ttk.Frame(self.url_frame)
        url_row.pack(fill="x", pady=(self.px(6), 0))
        url_entry = ttk.Entry(url_row, textvariable=self.url_var)
        url_entry.pack(side="left", fill="x", expand=True)
        url_entry.bind("<Return>", lambda e: self._connect_url())
        ttk.Button(url_row, text="Connect", command=self._connect_url).pack(side="left", padx=(self.px(6), 0))
        ttk.Label(self.url_frame, text="e.g. http://192.168.1.50:8080/video (IP Webcam / DroidCam app)",
                  foreground=self.muted, font=("Segoe UI", 8)).pack(anchor="w", pady=(self.px(2), 0))
        self.url_anchor = ttk.Frame(tab)
        self.url_anchor.pack(fill="x")

        sens = self._section(tab, "Sensitivity")
        self.sens_var = tk.DoubleVar(value=trigger_to_slider(self.s.trigger_percent))
        ttk.Scale(sens, from_=0, to=100, variable=self.sens_var,
                  command=lambda v: self._sensitivity_changed()).pack(fill="x")
        ends = ttk.Frame(tab)
        ends.pack(fill="x")
        ttk.Label(ends, text="More sensitive", foreground=self.muted, font=("Segoe UI", 8)).pack(side="left")
        ttk.Label(ends, text="Less sensitive", foreground=self.muted, font=("Segoe UI", 8)).pack(side="right")
        self.sens_label = ttk.Label(tab, text="", font=("Segoe UI", 9))
        self.sens_label.pack(anchor="w", pady=(self.px(4), 0))
        ttk.Label(tab, text="Watch the bar under the picture: it should stay below the red line while "
                            "nobody is around, and jump past it when someone walks in.",
                  wraplength=self.px(300), foreground=self.muted, font=("Segoe UI", 8),
                  justify="left").pack(anchor="w", pady=(self.px(4), 0))
        self._sensitivity_changed(save=False)

        ttk.Button(tab, text="Advanced detection settings…", command=self.open_advanced).pack(
            anchor="w", pady=(self.px(14), 0))

    def _build_action_tab(self, nb):
        tab = ttk.Frame(nb, padding=(self.px(12), self.px(2), self.px(12), self.px(12)))
        nb.add(tab, text="Action")
        ttk.Label(tab, text="When someone is detected", font=("Segoe UI Semibold", 10)).pack(
            anchor="w", pady=(self.px(10), self.px(4)))

        self.action_var = tk.StringVar(value=self.s.action)
        for key in ("alt_tab", "app", "window", "minimize", "lock"):
            ttk.Radiobutton(tab, text=ACTIONS[key], value=key, variable=self.action_var,
                            command=self._action_changed).pack(anchor="w", pady=self.px(2))
            if key == "app":
                af = ttk.Frame(tab)
                af.pack(fill="x", padx=(self.px(28), 0), pady=(0, self.px(4)))
                self._apps: dict[str, str] = {}
                self.app_var = tk.StringVar(value=self.s.target_app_name or self.s.target_app)
                self.app_combo = ttk.Combobox(af, textvariable=self.app_var, state="readonly",
                                              postcommand=self._refresh_apps)
                self.app_combo.pack(fill="x")
                self.app_combo.bind("<<ComboboxSelected>>", lambda e: self._app_chosen())
                self.app_status = ttk.Label(af, text="", font=("Segoe UI", 8), foreground=self.muted,
                                            wraplength=self.px(290), justify="left")
                self.app_status.pack(anchor="w", pady=(self.px(2), 0))
            if key == "window":
                wf = ttk.Frame(tab)
                wf.pack(fill="x", padx=(self.px(28), 0), pady=(0, self.px(4)))
                self.win_var = tk.StringVar(value=self.s.target_window)
                self.win_combo = ttk.Combobox(wf, textvariable=self.win_var, postcommand=self._refresh_windows)
                self.win_combo.pack(fill="x")
                self.win_combo.bind("<<ComboboxSelected>>", lambda e: self._target_changed())
                self.win_combo.bind("<KeyRelease>", lambda e: self._target_changed())
                self.win_status = ttk.Label(wf, text="", font=("Segoe UI", 8), foreground=self.muted,
                                            wraplength=self.px(290), justify="left")
                self.win_status.pack(anchor="w", pady=(self.px(2), 0))

        ttk.Label(tab, text="Tip: for “a specific window” you can keep just part of the title, e.g. "
                            "“Google Docs”, so it still matches when the document name changes.",
                  wraplength=self.px(300), foreground=self.muted, font=("Segoe UI", 8),
                  justify="left").pack(anchor="w", pady=(self.px(6), 0))

        self.test_btn = ttk.Button(tab, text="Try it (runs in 3 seconds)", command=self._test_action)
        self.test_btn.pack(anchor="w", pady=(self.px(14), 0))
        self._action_changed(save=False)

    def _build_general_tab(self, nb):
        tab = ttk.Frame(nb, padding=(self.px(12), self.px(2), self.px(12), self.px(12)))
        nb.add(tab, text="General")

        keys = self._section(tab, "Keyboard shortcuts (work anywhere)")
        keys.columnconfigure(0, weight=1)
        self.hotkey_btns = {}
        for r, (name, label) in enumerate((("hide", "Hide screen now"), ("pause", "Pause / resume guarding"))):
            ttk.Label(keys, text=label).grid(row=r, column=0, sticky="w", pady=self.px(3))
            b = ttk.Button(keys, width=16, command=lambda n=name: self.capture_hotkey(n))
            b.grid(row=r, column=1, sticky="e", pady=self.px(3))
            self.hotkey_btns[name] = b
        self.hotkey_warn = ttk.Label(tab, text="", foreground=COLORS["red"], font=("Segoe UI", 8),
                                     wraplength=self.px(300), justify="left")
        self.hotkey_warn.pack(anchor="w")
        self._update_hotkey_buttons()

        opts = self._section(tab, "Startup")
        self.startup_var = tk.BooleanVar(value=self.s.start_with_windows)
        ttk.Checkbutton(opts, text="Start with Windows (in the tray, guarding)", variable=self.startup_var,
                        style="Switch.TCheckbutton", command=self._startup_changed).pack(anchor="w", pady=self.px(3))
        self.autoguard_var = tk.BooleanVar(value=self.s.guard_on_open)
        ttk.Checkbutton(opts, text="Start guarding as soon as the app opens", variable=self.autoguard_var,
                        style="Switch.TCheckbutton", command=self._autoguard_changed).pack(anchor="w", pady=self.px(3))
        ttk.Label(tab, text="Closing this window keeps Screen Guard running in the tray, near the clock. "
                            "Right-click the tray icon to quit.",
                  wraplength=self.px(300), foreground=self.muted, font=("Segoe UI", 8),
                  justify="left").pack(anchor="w", pady=(self.px(8), 0))

        btns = ttk.Frame(tab)
        btns.pack(fill="x", pady=(self.px(16), 0))
        ttk.Button(btns, text="Open log folder", command=self._open_data_dir).pack(side="left")
        ttk.Button(btns, text="Quit Screen Guard", command=self.quit).pack(side="right")
        ttk.Label(tab, text=f"Version {VERSION}", foreground=self.muted, font=("Segoe UI", 8)).pack(
            anchor="w", pady=(self.px(10), 0))

    # ─────────────────────────── camera ───────────────────────────

    def refresh_cameras(self, initial: bool = False, quiet: bool = False):
        """Re-scan cameras. A camera chosen by name (e.g. a GlideX phone camera) is
        remembered even while it's switched off, and reconnected when it comes back."""
        names = list_camera_names()
        if not initial and names == self.cam_names and quiet:
            pending = self._waiting_for and self._waiting_for in names
            if not pending:
                return
        self.cam_names = names
        if names:
            seen: dict[str, int] = {}
            items = []
            for n in names:
                seen[n] = seen.get(n, 0) + 1
                items.append(n if seen[n] == 1 else f"{n} ({seen[n]})")
        else:
            items = ["Camera 1", "Camera 2", "Camera 3"]
        self.cam_items = items + [URL_ITEM]
        if not quiet or initial:
            log.info("Cameras: %s", names or "(names unavailable)")

        if self.s.use_url and self.s.camera_url:
            self._waiting_for = None
            self.cam_combo["values"] = self.cam_items
            self.cam_var.set(URL_ITEM)
            self._show_url(True)
            self._set_source(self.s.camera_url)
            return
        self._show_url(False)

        wanted = self.s.camera_name
        if wanted and names and wanted not in names:
            # Remembered camera isn't plugged in / shared right now: wait for it.
            if self._waiting_for != wanted:
                log.info("Waiting for camera %r", wanted)
            self._waiting_for = wanted
            placeholder = f"{wanted} (off)"
            self.cam_combo["values"] = self.cam_items + [placeholder]
            self.cam_var.set(placeholder)
            self._set_source(None)
            return
        if self._waiting_for and wanted in names:
            log.info("Camera %r is back", wanted)
        self._waiting_for = None
        self.cam_combo["values"] = self.cam_items
        index = names.index(wanted) if wanted in names else min(self.s.camera_index, len(items) - 1)
        self.cam_var.set(items[index])
        self._use_camera_index(index)

    def _set_source(self, source):
        if source != self._current_source or source is None and self.engine.state != "none":
            self._current_source = source
            self.engine.set_source(source)

    def _use_camera_index(self, index: int):
        self.s.use_url = False
        if not self.cam_names:   # names unavailable: keep what was remembered
            name = self.s.camera_name
        else:
            name = self.cam_names[index] if index < len(self.cam_names) else ""
        if (index, name) != (self.s.camera_index, self.s.camera_name):
            self.s.camera_index, self.s.camera_name = index, name
            self.save_soon()
        self._set_source(("cam", name, index))

    def _camera_chosen(self):
        item = self.cam_var.get()
        if item == URL_ITEM:
            self._show_url(True)
            if self.url_var.get().strip():
                self._connect_url()
            return
        if item not in self.cam_items:      # the "(off)" placeholder
            return
        self._show_url(False)
        self._waiting_for = None
        self.cam_combo["values"] = self.cam_items
        self._use_camera_index(self.cam_items.index(item))

    def _watch_cameras(self):
        """Every few seconds: notice cameras appearing/disappearing (phone cameras
        come and go) and keep the chosen one connected."""
        try:
            if not self._quitting and not self.s.use_url and (
                    self._waiting_for or self.engine.state in ("failed", "lost")):
                self.refresh_cameras(quiet=True)
        finally:
            if not self._quitting:
                self.root.after(3000, self._watch_cameras)

    def _show_url(self, show: bool):
        if show:
            self.url_frame.pack(fill="x", before=self.url_anchor)
        else:
            self.url_frame.pack_forget()

    def _connect_url(self):
        url = self.url_var.get().strip()
        if "://" not in url:
            messagebox.showinfo(APP_NAME, "Type the full address shown in your phone camera app, "
                                          "for example:\nhttp://192.168.1.50:8080/video", parent=self.root)
            return
        self.s.camera_url, self.s.use_url = url, True
        self._waiting_for = None
        self._set_source(url)
        self.save_soon()

    def _sensitivity_changed(self, save: bool = True):
        p = round(slider_to_trigger(self.sens_var.get()), 1)
        self.s.trigger_percent = p
        self.sens_label.config(text=f"Hide when {p:g}% of the watched area changes")
        if save:
            self.save_soon()

    # ─────────────────────────── zone drawing ───────────────────────────

    def _zone_press(self, e):
        self._drag = (e.x, e.y)

    def _zone_drag(self, e):
        if self._drag:
            self.canvas.coords(self.zone_rect, *self._drag, e.x, e.y)

    def _zone_release(self, e):
        if not self._drag:
            return
        (x0, y0), self._drag = self._drag, None
        cw, ch = self.cw, self.ch
        l, r = sorted((max(0, min(cw, x0)), max(0, min(cw, e.x))))
        t, b = sorted((max(0, min(ch, y0)), max(0, min(ch, e.y))))
        if r - l < self.px(12) or b - t < self.px(12):
            self._draw_zone()
            return
        self.s.zone = [round(l / cw, 4), round(t / ch, 4), round(r / cw, 4), round(b / ch, 4)]
        self.engine.reset_background()
        self._draw_zone()
        self.save_soon()

    def _zone_reset(self, _e=None):
        self.s.zone = [0.0, 0.0, 1.0, 1.0]
        self.engine.reset_background()
        self._draw_zone()
        self.save_soon()

    def _draw_zone(self, color: str | None = None):
        z = self.s.zone
        inset = 1 if z == [0.0, 0.0, 1.0, 1.0] else 0
        self.canvas.coords(self.zone_rect, z[0] * self.cw + inset, z[1] * self.ch + inset,
                           z[2] * self.cw - inset, z[3] * self.ch - inset)
        if color:
            self.canvas.itemconfig(self.zone_rect, outline=color)

    # ─────────────────────────── action ───────────────────────────

    def _action_changed(self, save: bool = True):
        self.s.action = self.action_var.get()
        self.win_combo.config(state="normal" if self.s.action == "window" else "disabled")
        self.app_combo.config(state="readonly" if self.s.action == "app" else "disabled")
        self._target_changed(save=False)
        self._update_app_status()
        if save:
            self.save_soon()

    def _refresh_apps(self):
        self._apps = {}
        for exe, name in list_apps():
            label = name if name not in self._apps else f"{name} ({exe})"
            self._apps[label] = exe
        self.app_combo["values"] = list(self._apps)

    def _app_chosen(self):
        label = self.app_var.get()
        exe = self._apps.get(label)
        if exe:
            self.s.target_app, self.s.target_app_name = exe, label
            self.save_soon()
        self._update_app_status()

    def _update_app_status(self):
        if self.s.action != "app":
            self.app_status.config(text="")
        elif not self.s.target_app:
            self.app_status.config(text="Pick an app from the list (open it first).", foreground=COLORS["amber"])
        elif find_app_window(self.s.target_app) if IS_WINDOWS else False:
            self.app_status.config(text=f"✓ {self.s.target_app_name or self.s.target_app} is open – it will "
                                        f"come to the front as it is, on whatever tab you left it.",
                                   foreground=COLORS["green"])
        else:
            self.app_status.config(text="Not open right now – Screen Guard will minimize everything "
                                        "instead until it is.", foreground=COLORS["amber"])

    def _refresh_windows(self):
        titles = sorted({t for _, t in list_windows()}, key=str.lower)
        self.win_combo["values"] = titles

    def _target_changed(self, save: bool = True):
        self.s.target_window = self.win_var.get().strip()
        if self.s.action != "window":
            self.win_status.config(text="")
        elif not self.s.target_window:
            self.win_status.config(text="Pick a window from the list (open it first).",
                                   foreground=COLORS["amber"])
        else:
            match = find_window(self.s.target_window) if IS_WINDOWS else None
            if match:
                self.win_status.config(text=f"✓ Found: {match[1]}", foreground=COLORS["green"])
            else:
                self.win_status.config(text="Not open right now – Screen Guard will minimize everything "
                                            "instead until it is.", foreground=COLORS["amber"])
        if save:
            self.save_soon()

    def _test_action(self, n: int = 3):
        if n > 0:
            self.test_btn.config(text=f"Hiding in {n}…", state="disabled")
            self.root.after(1000, lambda: self._test_action(n - 1))
            return
        what = perform_action(self.s)
        self.test_btn.config(text="Try it (runs in 3 seconds)", state="normal")
        self.last_label.config(text=f"Test: {what}")

    # ─────────────────────────── guarding ───────────────────────────

    def set_guarding(self, on: bool):
        self.engine.set_guarding(on)
        log.info("Guarding %s", "on" if on else "off")
        self._update_guard_button()

    def _update_guard_button(self):
        if self.engine.guarding:
            self.guard_btn.config(text="Stop guarding", style="TButton")
            pause = self.s.hotkey_pause
            self.guard_sub.config(text=f"Your screen hides when motion is detected."
                                       + (f"  {pause} pauses." if pause else ""))
        else:
            self.guard_btn.config(text="Start guarding", style="Accent.TButton")
            self.guard_sub.config(text="Not guarding. You can still test the camera and settings.")

    def status(self):
        """(text, color) describing the current state."""
        st = self.engine.state
        v = self.engine.view()
        if st in ("starting", "connecting"):
            return "Connecting…", "amber"
        if st == "none" and self._waiting_for:
            return "Waiting for camera", "amber"
        if st in ("failed", "none"):
            return "No camera", "red"
        if st == "lost":
            return "Camera lost", "red"
        if v and v["frozen"]:
            return "Camera frozen", "red"
        if not self.engine.guarding:
            return "Off", "grey"
        if not v or v["phase"] == "starting":
            secs = math.ceil(v["countdown"]) if v else 0
            return (f"Starting in {secs}…" if secs else "Starting…"), "amber"
        if v["phase"] == "waiting":
            return "Guarding · settling", "amber"
        return "Guarding", "green"

    # ─────────────────────────── shortcuts ───────────────────────────

    def apply_hotkeys(self):
        failed = self.hotkeys.start({"hide": self.s.hotkey_hide, "pause": self.s.hotkey_pause})
        if failed:
            keys = ", ".join(self.s.hotkey_hide if n == "hide" else self.s.hotkey_pause for n in failed)
            self.hotkey_warn.config(text=f"{keys} is already used by another program. Click it to choose "
                                         f"a different shortcut.")
        else:
            self.hotkey_warn.config(text="")

    def _update_hotkey_buttons(self):
        for name, b in self.hotkey_btns.items():
            text = self.s.hotkey_hide if name == "hide" else self.s.hotkey_pause
            b.config(text=text or "None")

    def capture_hotkey(self, name: str):
        self.hotkeys.stop()  # so pressing the current shortcut reaches this dialog
        dlg = tk.Toplevel(self.root)
        dlg.title("Set shortcut")
        dlg.transient(self.root)
        dlg.resizable(False, False)
        style_title_bar(dlg, self.dark)
        frame = ttk.Frame(dlg, padding=self.px(20))
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="Press the new shortcut", font=("Segoe UI Semibold", 12)).pack(anchor="w")
        ttk.Label(frame, text="Use Ctrl, Alt or Shift with a key, e.g. Ctrl+Alt+H.\n"
                              "Esc cancels · Backspace removes the shortcut.",
                  foreground=self.muted).pack(anchor="w", pady=(self.px(4), self.px(12)))
        current = self.s.hotkey_hide if name == "hide" else self.s.hotkey_pause
        shown = ttk.Label(frame, text=current or "None", font=("Segoe UI Semibold", 16))
        shown.pack(pady=self.px(6))
        msg = ttk.Label(frame, text="", foreground=COLORS["amber"])
        msg.pack()

        def finish(value=None):
            if value is not None:
                if name == "hide":
                    self.s.hotkey_hide = value
                else:
                    self.s.hotkey_pause = value
                self.save_soon()
            dlg.destroy()
            self._update_hotkey_buttons()
            self._update_guard_button()
            self.apply_hotkeys()

        def on_key(e):
            vk = e.keycode if IS_WINDOWS else 0
            mods = held_modifiers()
            if not IS_WINDOWS:
                return
            if vk in MODIFIER_VKS:
                shown.config(text=format_hotkey(mods, 0).rsplit("+", 1)[0] + "+…" if mods else "…")
                return
            if vk == 0x1B and not mods:
                finish()
                return
            if vk in (0x08, 0x2E) and not mods:
                finish("")
                return
            if not mods and not (0x70 <= vk <= 0x87 or vk in (0x13, 0x91)):
                msg.config(text="Add Ctrl, Alt or Shift to that key.")
                return
            text = format_hotkey(mods, vk)
            other = self.s.hotkey_pause if name == "hide" else self.s.hotkey_hide
            if text == other:
                msg.config(text="That shortcut is already used for the other action.")
                return
            shown.config(text=text)
            dlg.after(250, lambda: finish(text))
            return "break"

        dlg.bind("<KeyPress>", on_key)
        dlg.protocol("WM_DELETE_WINDOW", finish)
        dlg.update_idletasks()
        x = self.root.winfo_rootx() + (self.root.winfo_width() - dlg.winfo_reqwidth()) // 2
        y = self.root.winfo_rooty() + (self.root.winfo_height() - dlg.winfo_reqheight()) // 3
        dlg.geometry(f"+{max(0, x)}+{max(0, y)}")
        dlg.grab_set()
        dlg.focus_force()

    # ─────────────────────────── general ───────────────────────────

    def _startup_changed(self):
        want = self.startup_var.get()
        ok, state = set_startup_detail(want)
        if ok or not want:
            self.s.start_with_windows = want
        else:
            self.startup_var.set(False)
            self.s.start_with_windows = False
            if state == "disabled_by_user":
                if messagebox.askyesno(
                    APP_NAME,
                    "Screen Guard startup was turned off in Windows Startup Apps (or Task Manager).\n\n"
                    "Open Windows Startup settings so you can turn it back on?",
                    parent=self.root,
                ):
                    try:
                        os.startfile("ms-settings:startupapps")  # type: ignore[attr-defined]
                    except Exception:
                        pass
            elif state == "disabled_by_policy":
                messagebox.showwarning(
                    APP_NAME,
                    "Startup for Screen Guard is disabled by your device's system policy.",
                    parent=self.root,
                )
            else:
                messagebox.showwarning(
                    APP_NAME,
                    "Windows didn't allow Screen Guard to add itself to startup.",
                    parent=self.root,
                )
        self.save_soon()

    def _autoguard_changed(self):
        self.s.guard_on_open = self.autoguard_var.get()
        self.save_soon()

    def _open_data_dir(self):
        try:
            os.startfile(data_dir())  # type: ignore[attr-defined]
        except Exception:
            messagebox.showinfo(APP_NAME, data_dir(), parent=self.root)

    def open_advanced(self):
        dlg = tk.Toplevel(self.root)
        dlg.title("Advanced detection settings")
        dlg.transient(self.root)
        dlg.resizable(False, False)
        style_title_bar(dlg, self.dark)
        frame = ttk.Frame(dlg, padding=self.px(20))
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(0, weight=1)
        rows = [
            ("pixel_threshold", "Pixel change threshold", "How different a pixel must be to count as changed. "
             "Raise it if a noisy or dark camera triggers by itself.", 5, 100, 1),
            ("learn_rate", "Background adapt speed", "How quickly slow light changes are ignored.", 0.01, 0.5, 0.01),
            ("arm_delay", "Delay after Start (s)", "Time to get settled after pressing Start guarding.", 0, 30, 1),
            ("quiet_to_rearm", "Calm time before it can hide again (s)", "After hiding, the area must be still "
             "this long before it can hide again (one person walking in = one hide).", 0.2, 10, 0.2),
            ("rearm_timeout", "Hide again anyway after (s)", "If someone keeps moving in the area, hide again "
             "after this long.", 1, 120, 1),
        ]
        vars_ = {}
        for r, (key, label, help_, lo, hi, step) in enumerate(rows):
            ttk.Label(frame, text=label, font=("Segoe UI Semibold", 9)).grid(row=2 * r, column=0, sticky="w",
                                                                            pady=(self.px(8), 0))
            ttk.Label(frame, text=help_, foreground=self.muted, font=("Segoe UI", 8), wraplength=self.px(300),
                      justify="left").grid(row=2 * r + 1, column=0, sticky="w")
            var = tk.StringVar(value=f"{getattr(self.s, key):g}")
            sp = ttk.Spinbox(frame, from_=lo, to=hi, increment=step, textvariable=var, width=8)
            sp.grid(row=2 * r, column=1, rowspan=2, sticky="e", padx=(self.px(16), 0))
            vars_[key] = (var, lo, hi)

            def apply(*_a, key=key):
                var_, lo_, hi_ = vars_[key]
                try:
                    val = float(var_.get())
                except ValueError:
                    return
                val = min(hi_, max(lo_, val))
                setattr(self.s, key, int(val) if key == "pixel_threshold" else val)
                self.save_soon()
            var.trace_add("write", apply)

        def reset():
            d = Settings()
            for key, (var, _lo, _hi) in vars_.items():
                var.set(f"{getattr(d, key):g}")

        btns = ttk.Frame(frame)
        btns.grid(row=2 * len(rows), column=0, columnspan=2, sticky="ew", pady=(self.px(18), 0))
        ttk.Button(btns, text="Reset to defaults", command=reset).pack(side="left")
        ttk.Button(btns, text="Done", style="Accent.TButton", command=dlg.destroy).pack(side="right")
        dlg.update_idletasks()
        x = self.root.winfo_rootx() + (self.root.winfo_width() - dlg.winfo_reqwidth()) // 2
        y = self.root.winfo_rooty() + (self.root.winfo_height() - dlg.winfo_reqheight()) // 3
        dlg.geometry(f"+{max(0, x)}+{max(0, y)}")
        dlg.grab_set()

    # ─────────────────────────── window & lifecycle ───────────────────────────

    def post(self, *event):
        self.events.put(event)

    def _on_hotkey(self, name: str):
        """Runs on the shortcut thread, so hiding happens instantly."""
        if name == "hide":
            try:
                what = perform_action(self.s)
                log.info("Hide shortcut: %s", what)
            except Exception:
                log.exception("Hide shortcut failed")
        else:
            self.post("hotkey", name)

    def save_soon(self):
        if self._save_job:
            self.root.after_cancel(self._save_job)
        self._save_job = self.root.after(500, self._save_now)

    def _save_now(self):
        self._save_job = None
        self.s.save()

    def show_window(self):
        self.root.deiconify()
        style_title_bar(self.root, self.dark)
        self.root.lift()
        self.root.attributes("-topmost", True)
        self.root.after(200, lambda: self.root.attributes("-topmost", False))
        self.root.focus_force()

    def hide_to_tray(self):
        self.root.withdraw()
        if not self.s.tray_hint_shown:
            self.s.tray_hint_shown = True
            self.save_soon()
            self.tray.notify("Still running in the tray. Click the icon to open it, "
                             "or right-click it to quit.")

    def quit(self):
        if self._quitting:
            return
        self._quitting = True
        log.info("Quitting")
        self.engine.stop()
        self.hotkeys.stop()
        self.tray.stop()
        if self._save_job:
            self.root.after_cancel(self._save_job)
        self.s.save()
        self.root.destroy()

    def _on_tk_error(self, exc, val, tb):
        log.error("UI error", exc_info=(exc, val, tb))
        if not self._error_shown:
            self._error_shown = True
            messagebox.showerror(APP_NAME, f"Something went wrong:\n{val}\n\nDetails were saved to the "
                                           f"log file (General → Open log folder).", parent=self.root)

    def _poll(self):
        try:
            while True:
                ev = self.events.get_nowait()
                kind = ev[0]
                if kind == "show":
                    self.show_window()
                elif kind == "toggle":
                    self.set_guarding(not self.engine.guarding)
                elif kind == "hide_now_tray":
                    self.root.after(250, lambda: perform_action(self.s))  # let the tray menu close first
                elif kind == "hotkey":
                    self.set_guarding(not self.engine.guarding)
                    self.tray.notify("Guarding resumed" if self.engine.guarding else "Guarding paused")
                elif kind == "quit":
                    self.quit()
                    return
                elif kind == "triggered":
                    _, pct, ms, what = ev
                    self._trigger_count += 1
                    self.last_label.config(
                        text=f"Last hidden at {time.strftime('%H:%M:%S')} – {what} "
                             f"({pct:.1f}% motion, {ms:.0f} ms) · {self._trigger_count} so far")
        except queue.Empty:
            pass
        text, color = self.status()
        if color == "red" and self.engine.guarding and not self._outage_notified:
            self._outage_notified = True
            self.tray.notify(f"{text} – Screen Guard can't see anyone right now.")
        elif color != "red":
            self._outage_notified = False
        if (text, color) != self._last_status:
            self._last_status = (text, color)
            self.status_label.config(text=text, bg=COLORS[color])
            self.tray.update(self.engine.guarding, text)
        elif self.tray._guarding != self.engine.guarding:
            self.tray.update(self.engine.guarding, text)
        if self.guard_btn.cget("text") != ("Stop guarding" if self.engine.guarding else "Start guarding"):
            self._update_guard_button()
        self.root.after(50, self._poll)

    def _canvas_message(self) -> str:
        st = self.engine.state
        if st in ("starting", "connecting"):
            return "Connecting to the camera…"
        if st == "none" and self._waiting_for:
            return (f"Waiting for “{self._waiting_for}”…\n\n"
                    "For a GlideX phone camera: open GlideX on the phone and the PC and start "
                    "Shared Cam.\nScreen Guard connects by itself as soon as it appears.")
        if st == "none":
            return "Choose a camera on the right."
        if st == "failed":
            detail = _last_report.get(self._current_source, "")
            return ("Can't open this camera." + (f"\n({detail})" if detail else "") + "\n\nIt may be unplugged, or in use by another app "
                    "(Zoom, Teams, Camera…). Close that app or pick another camera.\n"
                    "Phone cameras (GlideX, DroidCam…): start sharing on the phone first.\n\n"
                    "Retrying automatically.")
        if st == "lost":
            return "The camera stopped sending pictures.\nReconnecting…"
        return ""

    def _render(self):
        if self._quitting:
            return
        try:
            if self.root.state() in ("normal", "zoomed"):
                self._render_frame()
        finally:
            self.root.after(40, self._render)

    def _render_frame(self):
        v = self.engine.view()
        if v is None:
            self.canvas.itemconfig(self.canvas_msg, text=self._canvas_message(), state="normal")
            self.canvas.itemconfig(self.canvas_img, state="hidden")
            self.canvas.itemconfig(self.zone_rect, state="hidden")
            self.meter.coords(self.meter_fill, 0, 0, 0, 0)
            self.motion_label.config(text="Motion –")
            self.fps_label.config(text="")
            return
        if v is self._last_view:
            return
        self._last_view = v

        small, mask = v["small"], v["mask"]
        x1, y1, x2, y2 = v["zone"]
        sh, sw = small.shape[:2]
        ch = max(self.px(120), round(self.cw * sh / sw))
        if ch != self.ch:
            self.ch = ch
            self.canvas.config(height=ch)
            self.canvas.coords(self.canvas_msg, self.cw // 2, ch // 2)
        img = cv2.convertScaleAbs(small, alpha=0.35)
        img[y1:y2, x1:x2] = small[y1:y2, x1:x2]
        if mask is not None and mask.shape == (y2 - y1, x2 - x1):
            region = img[y1:y2, x1:x2]
            m = mask > 0
            region[m] = (region[m] * 0.35 + np.array([40, 60, 255]) * 0.65).astype(np.uint8)
        rgb = cv2.resize(cv2.cvtColor(img, cv2.COLOR_BGR2RGB), (self.cw, self.ch), interpolation=cv2.INTER_LINEAR)
        pil = Image.fromarray(rgb)
        if self._photo is None or self._photo_size != pil.size:
            self._photo = ImageTk.PhotoImage(pil)
            self._photo_size = pil.size
            self.canvas.itemconfig(self.canvas_img, image=self._photo)
        else:
            self._photo.paste(pil)

        msg = "⚠ The camera picture is frozen (phone asleep or camera app closed?)" if v["frozen"] else ""
        self.canvas.itemconfig(self.canvas_msg, text=msg, state="normal" if msg else "hidden")
        self.canvas.itemconfig(self.canvas_img, state="normal")
        self.canvas.itemconfig(self.zone_rect, state="normal")
        if not self._drag:
            self._draw_zone("#ef4444" if v["motion"] else "#22c55e")

        pct, trig = v["percent"], self.s.trigger_percent
        top = max(trig * 3, 5.0)
        mh = self.px(10)
        self.meter.coords(self.meter_fill, 0, 0, self.cw * min(1.0, pct / top), mh)
        self.meter.itemconfig(self.meter_fill, fill="#ef4444" if v["motion"] else "#22c55e")
        mx = self.cw * trig / top
        self.meter.coords(self.meter_mark, mx, 0, mx, mh)
        self.motion_label.config(text=f"Motion {pct:4.1f}%   ·   hides at {trig:g}%")
        self.fps_label.config(text=f"{v['fps']:.0f} FPS")


# ════════════════════════════════════════════════════════════════════
#  Entry point
# ════════════════════════════════════════════════════════════════════

def main() -> None:
    setup_logging()
    background = "--background" in sys.argv
    instance = None
    if IS_WINDOWS:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass
        if not is_packaged():
            try:
                ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
            except Exception:
                pass
        instance = SingleInstance()
        if instance.already_running:
            instance.wake_other()
            return

    settings, first_run = Settings.load()
    root = tk.Tk()
    root.withdraw()
    try:
        App(root, settings, first_run, background, instance)
    except Exception as e:
        log.exception("Startup failed")
        messagebox.showerror(APP_NAME, f"Screen Guard couldn't start:\n{e}\n\nLog: {data_dir()}")
        return
    root.mainloop()


if __name__ == "__main__":
    main()
