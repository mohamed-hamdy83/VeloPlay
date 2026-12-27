"""Windows 11 DWM integration helpers."""

from __future__ import annotations

import ctypes
import logging
import os
import subprocess
import sys
from ctypes import wintypes
from pathlib import Path

DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_CAPTION_COLOR = 35
DWMWA_BORDER_COLOR = 34

GWL_STYLE = -16
GWL_EXSTYLE = -20
GWLP_HWNDPARENT = -8
WS_THICKFRAME = 0x00040000
WS_EX_TOPMOST = 0x00000008
HWND_TOP = 0
HWND_TOPMOST = -1
HWND_NOTOPMOST = -2
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
SW_RESTORE = 9

# Win32 SHFileOperationW constants for moving files/folders to the Recycle Bin
FO_DELETE = 0x0003
FOF_SILENT = 0x0004
FOF_NOCONFIRMATION = 0x0010
FOF_ALLOWUNDO = 0x0040
FOF_NOERRORUI = 0x0400


class _SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("wFunc", wintypes.UINT),
        ("pFrom", wintypes.LPCWSTR),
        ("pTo", wintypes.LPCWSTR),
        ("fFlags", wintypes.WORD),
        ("fAnyOperationsAborted", wintypes.BOOL),
        ("hNameMappings", ctypes.c_void_p),
        ("lpszProgressTitle", wintypes.LPCWSTR),
    ]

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


def ensure_frameless_thickframe(hwnd: int) -> None:
    """Ensure WS_THICKFRAME is set for native OS resize without restoring visible chrome."""
    if sys.platform != "win32" or not hwnd:
        return
    try:
        user32 = ctypes.windll.user32
        user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.GetWindowLongW.restype = ctypes.c_long
        user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
        user32.SetWindowLongW.restype = ctypes.c_long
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
        h = wintypes.HWND(int(hwnd))
        style = int(user32.GetWindowLongW(h, GWL_STYLE))
        if not (style & WS_THICKFRAME):
            user32.SetWindowLongW(h, GWL_STYLE, style | WS_THICKFRAME)
            user32.SetWindowPos(
                h,
                None,
                0,
                0,
                0,
                0,
                SWP_FRAMECHANGED | SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE,
            )
    except Exception as exc:
        log.debug("Failed to apply WS_THICKFRAME: %s", exc)


def set_pip_window_ownership(pip_hwnd: int, owner_hwnd: int, *, topmost: bool) -> None:
    """Configure PiP window GWLP_HWNDPARENT, topmost state, and WS_THICKFRAME safely."""
    if sys.platform != "win32" or not pip_hwnd:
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

        ph = wintypes.HWND(int(pip_hwnd))
        target_owner = int(owner_hwnd) if owner_hwnd and not topmost else 0
        current_owner = int(get_long_ptr(ph, GWLP_HWNDPARENT) or 0)
        if current_owner != target_owner:
            set_long_ptr(ph, GWLP_HWNDPARENT, ctypes.c_void_p(target_owner))

        ensure_frameless_thickframe(pip_hwnd)
        insert_after = HWND_TOPMOST if topmost else HWND_NOTOPMOST
        user32.SetWindowPos(
            ph,
            wintypes.HWND(insert_after),
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
        )
    except Exception as exc:
        log.debug("Failed to configure PiP ownership: %s", exc)


def sync_child_hwnd_geometry(
    child_hwnd: int,
    parent_hwnd: int,
    client_x: int,
    client_y: int,
    width_px: int,
    height_px: int,
) -> None:
    """Synchronously position/resize a native child HWND inside parent_hwnd.

    Used for MpvSurface when its non-native Qt ancestor (PlayerView) moves in
    in-window Mini-PiP mode without changing MpvSurface's layout-local rect.
    """
    if sys.platform != "win32" or not child_hwnd or not parent_hwnd:
        return
    try:
        user32 = ctypes.windll.user32
        ch = wintypes.HWND(int(child_hwnd))
        ph = wintypes.HWND(int(parent_hwnd))
        rect = wintypes.RECT()
        if user32.GetWindowRect(ch, ctypes.byref(rect)):
            pt = wintypes.POINT(rect.left, rect.top)
            user32.ScreenToClient(ph, ctypes.byref(pt))
            cur_w = rect.right - rect.left
            cur_h = rect.bottom - rect.top
            if (
                pt.x == client_x
                and pt.y == client_y
                and cur_w == width_px
                and cur_h == height_px
            ):
                return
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
        user32.SetWindowPos(
            ch,
            wintypes.HWND(HWND_TOP),
            int(client_x),
            int(client_y),
            max(1, int(width_px)),
            max(1, int(height_px)),
            SWP_NOZORDER | SWP_NOACTIVATE,
        )
    except Exception as exc:
        log.debug("Failed to sync child HWND geometry: %s", exc)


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


def move_to_recycle_bin(
    paths: list[str | Path],
    hwnd: int = 0,
) -> tuple[bool, int, bool]:
    """Move files or folders to the Windows Recycle Bin via SHFileOperationW.

    Returns (succeeded, win32_result_code, aborted). Missing paths are skipped.
    Uses only ctypes/shell32 with zero external dependencies.
    """
    if sys.platform != "win32":
        return False, -1, False

    targets: list[str] = []
    seen: set[str] = set()
    for raw in paths:
        p = Path(raw)
        if not p.exists():
            continue
        norm = os.path.normpath(str(p.resolve()))
        key = os.path.normcase(norm)
        if key not in seen:
            seen.add(key)
            targets.append(norm)

    if not targets:
        return True, 0, False

    # pFrom must be double-null-terminated.
    p_from = "\0".join(targets) + "\0\0"
    op = _SHFILEOPSTRUCTW()
    op.hwnd = wintypes.HWND(int(hwnd)) if hwnd else None
    op.wFunc = FO_DELETE
    op.pFrom = p_from
    op.pTo = None
    op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
    op.fAnyOperationsAborted = False
    op.hNameMappings = None
    op.lpszProgressTitle = None

    try:
        shell32 = ctypes.windll.shell32
        shell32.SHFileOperationW.argtypes = [ctypes.POINTER(_SHFILEOPSTRUCTW)]
        shell32.SHFileOperationW.restype = ctypes.c_int
        result = int(shell32.SHFileOperationW(ctypes.byref(op)))
        aborted = bool(op.fAnyOperationsAborted)
        return (result == 0 and not aborted), result, aborted
    except Exception as exc:
        log.error("SHFileOperationW failed for %d paths: %s", len(targets), exc)
        return False, -1, False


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
