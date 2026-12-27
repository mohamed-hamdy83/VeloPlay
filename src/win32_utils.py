"""Windows 11 DWM integration helpers."""

from __future__ import annotations

import ctypes
import logging
import subprocess
import sys
from ctypes import wintypes
from pathlib import Path

DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_CAPTION_COLOR = 35
DWMWA_BORDER_COLOR = 34

GWL_EXSTYLE = -20
GWLP_HWNDPARENT = -8
WS_EX_TOPMOST = 0x00000008
HWND_TOP = 0
HWND_TOPMOST = -1
HWND_NOTOPMOST = -2
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
SW_RESTORE = 9

log = logging.getLogger(__name__)


def is_hwnd_topmost(hwnd: int) -> bool:
    """Return True if the given HWND currently has WS_EX_TOPMOST."""
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        user32 = ctypes.windll.user32
        user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.GetWindowLongW.restype = ctypes.c_long
        return bool(user32.GetWindowLongW(wintypes.HWND(int(hwnd)), GWL_EXSTYLE) & WS_EX_TOPMOST)
    except Exception:
        return False


def ensure_overlay_zorder(
    overlay_hwnd: int,
    owner_hwnd: int,
    *,
    force_topmost: bool | None = None,
) -> None:
    """Ensure a frameless tool overlay stays owned by and positioned above owner_hwnd.

    In normal mode, uses non-activating Win32 calls without HWND_TOPMOST so the
    overlay never floats over unrelated applications during Alt-Tab. When the
    owner window itself is topmost (e.g. Picture-in-Picture mode), promotes the
    overlay to HWND_TOPMOST so it stays above the PiP video surface, and clears
    HWND_TOPMOST cleanly via HWND_NOTOPMOST upon returning to normal mode.
    """
    if sys.platform != "win32" or not overlay_hwnd or not owner_hwnd:
        return
    try:
        user32 = ctypes.windll.user32
        set_long_ptr = (
            user32.SetWindowLongPtrW
            if hasattr(user32, "SetWindowLongPtrW")
            else user32.SetWindowLongW
        )
        get_long_ptr = (
            user32.GetWindowLongPtrW
            if hasattr(user32, "GetWindowLongPtrW")
            else user32.GetWindowLongW
        )
        get_long_ptr.argtypes = [wintypes.HWND, ctypes.c_int]
        get_long_ptr.restype = ctypes.c_void_p
        set_long_ptr.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
        set_long_ptr.restype = ctypes.c_void_p
        user32.SetWindowPos.argtypes = [
            wintypes.HWND,
            wintypes.HWND,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint,
        ]
        user32.SetWindowPos.restype = wintypes.BOOL

        ov_h = wintypes.HWND(int(overlay_hwnd))
        ow_h = wintypes.HWND(int(owner_hwnd))
        current_owner = get_long_ptr(ov_h, GWLP_HWNDPARENT) or 0
        if int(current_owner) != int(owner_hwnd):
            set_long_ptr(ov_h, GWLP_HWNDPARENT, ctypes.c_void_p(int(owner_hwnd)))

        want_topmost = is_hwnd_topmost(owner_hwnd) if force_topmost is None else bool(force_topmost)
        if want_topmost:
            insert_after = HWND_TOPMOST
        elif is_hwnd_topmost(overlay_hwnd):
            insert_after = HWND_NOTOPMOST
        else:
            insert_after = HWND_TOP

        user32.SetWindowPos(
            ov_h,
            wintypes.HWND(insert_after),
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
        )
    except Exception as exc:
        log.debug("Failed to sync overlay z-order: %s", exc)


def disable_child_hwnd_input(parent_hwnd: int) -> tuple[list[int], list[int]]:
    """Disable Win32 mouse/keyboard input on all child HWNDs inside parent_hwnd.

    Returns (all_child_hwnds, still_enabled_child_hwnds). Disabling libmpv's
    embedded child HWND lets Windows route real mouse clicks, double-clicks,
    wheel scrolling, and hover movement straight to the parent Qt widget.
    """
    if sys.platform != "win32" or not parent_hwnd:
        return [], []
    all_children: list[int] = []
    still_enabled: list[int] = []
    try:
        user32 = ctypes.windll.user32
        enum_proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        user32.EnumChildWindows.argtypes = [wintypes.HWND, enum_proc_type, wintypes.LPARAM]
        user32.EnumChildWindows.restype = wintypes.BOOL
        user32.IsWindowEnabled.argtypes = [wintypes.HWND]
        user32.IsWindowEnabled.restype = wintypes.BOOL
        user32.EnableWindow.argtypes = [wintypes.HWND, wintypes.BOOL]
        user32.EnableWindow.restype = wintypes.BOOL

        def _callback(child_hwnd: int, _lparam: int) -> bool:
            if not child_hwnd:
                return True
            hwnd_int = int(child_hwnd)
            all_children.append(hwnd_int)
            child_h = wintypes.HWND(hwnd_int)
            if user32.IsWindowEnabled(child_h):
                user32.EnableWindow(child_h, False)
            if user32.IsWindowEnabled(child_h):
                still_enabled.append(hwnd_int)
            return True

        cb = enum_proc_type(_callback)
        user32.EnumChildWindows(wintypes.HWND(int(parent_hwnd)), cb, 0)
    except Exception as exc:
        log.debug("Failed to disable child HWND input for %s: %s", parent_hwnd, exc)
    return all_children, still_enabled


def bring_window_to_front(hwnd: int) -> None:
    """Restore (if minimized) and nudge an existing window to the foreground on Windows."""
    if sys.platform != "win32" or not hwnd:
        return
    try:
        user32 = ctypes.windll.user32
        h = wintypes.HWND(int(hwnd))
        if user32.IsIconic(h):
            user32.ShowWindow(h, SW_RESTORE)
        user32.SetForegroundWindow(h)
    except Exception as exc:
        log.debug("Failed to bring window to front: %s", exc)


def get_windows_double_click_time_ms(default: int = 500) -> int:
    """Return the system double-click threshold in ms (clamped to a sensible range)."""
    if sys.platform != "win32":
        return default
    try:
        val = int(ctypes.windll.user32.GetDoubleClickTime())
        return max(200, min(700, val))
    except Exception:
        return default


def subprocess_no_window_kwargs() -> dict[str, object]:
    """Return kwargs that suppress console windows for child processes on Windows."""
    if sys.platform != "win32":
        return {}
    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    return {
        "creationflags": subprocess.CREATE_NO_WINDOW,
        "startupinfo": startupinfo,
    }


def open_in_explorer(path: str | Path) -> None:
    """Open Windows File Explorer pointing to the given file or folder."""
    target = Path(path).resolve()
    if not target.exists():
        parent = target.parent
        if parent.exists():
            subprocess.Popen(["explorer.exe", str(parent)])
        return
    if target.is_file():
        subprocess.Popen(["explorer.exe", "/select,", str(target)])
    else:
        subprocess.Popen(["explorer.exe", str(target)])


def apply_dark_titlebar(hwnd: int) -> bool:
    """Enable native Windows 11 dark titlebar on the given HWND."""
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        dwmapi = ctypes.windll.dwmapi
        value = ctypes.c_int(1)
        result = dwmapi.DwmSetWindowAttribute(
            wintypes.HWND(hwnd),
            ctypes.c_uint(DWMWA_USE_IMMERSIVE_DARK_MODE),
            ctypes.byref(value),
            ctypes.sizeof(value),
        )
        # Match titlebar caption color to VeloPlay dark slate (#121418 -> COLORREF 0x00181412)
        caption_color = ctypes.c_uint(0x00181412)
        dwmapi.DwmSetWindowAttribute(
            wintypes.HWND(hwnd),
            ctypes.c_uint(DWMWA_CAPTION_COLOR),
            ctypes.byref(caption_color),
            ctypes.sizeof(caption_color),
        )
        border_color = ctypes.c_uint(0x00382F2A)  # #2A2F38 in BGR
        dwmapi.DwmSetWindowAttribute(
            wintypes.HWND(hwnd),
            ctypes.c_uint(DWMWA_BORDER_COLOR),
            ctypes.byref(border_color),
            ctypes.sizeof(border_color),
        )
        return result == 0
    except Exception as exc:
        log.warning("Failed to apply Windows 11 dark titlebar: %s", exc)
        return False
