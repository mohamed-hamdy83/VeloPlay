"""Unified frameless PiP window & DPI-aware resize / aspect-ratio lock helpers.

Used by BOTH:
- Automatic in-app Mini-PiP (`PipWindow`, owned by MainWindow via GWLP_HWNDPARENT, non-topmost)
- Manual floating desktop PiP (`MainWindow` in topmost frameless mode)

Sharing these pure geometry and Win32 message helpers guarantees zero duplication,
smooth native resizing on all 8 edges/corners, aspect-ratio locking, and full
button clickability along the compact bottom bar.
"""

from __future__ import annotations

import ctypes
import sys
from collections.abc import Callable
from ctypes import wintypes

from PySide6.QtCore import QPoint, QRect, Qt, Signal
from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget

from src.win32_utils import set_pip_window_ownership

# Shared PiP sizing constants
PIP_MIN_WIDTH = 260
PIP_DEFAULT_WIDTH = 360
PIP_DEFAULT_HEIGHT = 203
PIP_MAX_WIDTH_RATIO = 0.80
PIP_RESIZE_BORDER = 7
PIP_CLAMP_MARGIN = 8
PIP_DEFAULT_MARGIN = 16
PIP_DEFAULT_ASPECT = 16.0 / 9.0
PIP_RESIZE_COALESCE_MS = 24
PIP_RESIZE_MIN_DELTA_PX = 4


def should_apply_coalesced_resize(
    cur_w: int,
    cur_h: int,
    last_w: int,
    last_h: int,
    min_delta_px: int = PIP_RESIZE_MIN_DELTA_PX,
) -> bool:
    """Return True when the PiP size delta warrants an intermediate libmpv HWND resize."""
    threshold = max(1, int(min_delta_px))
    return abs(int(cur_w) - int(last_w)) >= threshold or abs(int(cur_h) - int(last_h)) >= threshold

# Win32 message & hit-test constants
WM_NCCALCSIZE = 0x0083
WM_NCHITTEST = 0x0084
WM_SIZING = 0x0214
WM_ENTERSIZEMOVE = 0x0231
WM_EXITSIZEMOVE = 0x0232

MONITOR_DEFAULTTONEAREST = 2

HTTRANSPARENT = -1
HTCLIENT = 1
HTLEFT = 10
HTRIGHT = 11
HTTOP = 12
HTTOPLEFT = 13
HTTOPRIGHT = 14
HTBOTTOM = 15
HTBOTTOMLEFT = 16
HTBOTTOMRIGHT = 17

WMSZ_LEFT = 1
WMSZ_RIGHT = 2
WMSZ_TOP = 3
WMSZ_TOPLEFT = 4
WMSZ_TOPRIGHT = 5
WMSZ_BOTTOM = 6
WMSZ_BOTTOMLEFT = 7
WMSZ_BOTTOMRIGHT = 8


def compute_pip_aspect_ratio(video_w: int, video_h: int, par: float = 1.0) -> float:
    """Return a clean display aspect ratio for PiP, defaulting to 16:9 when unknown."""
    try:
        w = float(video_w)
        h = float(video_h)
        p = float(par) if par and par > 0 else 1.0
        if w > 0.0 and h > 0.0:
            ratio = (w * p) / h
            return max(0.4, min(4.0, ratio))
    except (TypeError, ValueError):
        pass
    return PIP_DEFAULT_ASPECT


def compute_pip_size_for_width(
    width: int,
    aspect: float,
    *,
    max_width: int,
    min_width: int = PIP_MIN_WIDTH,
) -> tuple[int, int]:
    """Compute aspect-locked (width, height) clamped cleanly between min_width and max_width."""
    eff_aspect = aspect if aspect > 0.0 else PIP_DEFAULT_ASPECT
    eff_max_w = max(min_width, int(max_width))
    clamped_w = max(int(min_width), min(int(round(width)), eff_max_w))
    height = max(100, int(round(clamped_w / eff_aspect)))
    return clamped_w, height


def clamp_rect_within_bounds(
    rect: QRect,
    bounds: QRect,
    margin: int = PIP_CLAMP_MARGIN,
) -> QRect:
    """Clamp rect size and top-left position cleanly within bounds leaving margin."""
    avail_w = max(PIP_MIN_WIDTH, bounds.width() - margin * 2)
    avail_h = max(146, bounds.height() - margin * 2)
    w = min(max(1, rect.width()), avail_w)
    h = min(max(1, rect.height()), avail_h)
    min_x = bounds.left() + margin
    min_y = bounds.top() + margin
    max_x = max(min_x, bounds.right() - w - margin + 1)
    max_y = max(min_y, bounds.bottom() - h - margin + 1)
    x = max(min_x, min(rect.x(), max_x))
    y = max(min_y, min(rect.y(), max_y))
    return QRect(x, y, w, h)


def compute_nchittest_code(
    local_x: int,
    local_y: int,
    width: int,
    height: int,
    border: int = PIP_RESIZE_BORDER,
) -> int:
    """Return Win32 HT* resize edge/corner code for a point local to the PiP window."""
    if width <= 0 or height <= 0:
        return HTCLIENT
    b = max(4, int(border))
    left = local_x < b
    right = local_x >= width - b
    top = local_y < b
    bottom = local_y >= height - b
    if top and left:
        return HTTOPLEFT
    if top and right:
        return HTTOPRIGHT
    if bottom and left:
        return HTBOTTOMLEFT
    if bottom and right:
        return HTBOTTOMRIGHT
    if left:
        return HTLEFT
    if right:
        return HTRIGHT
    if top:
        return HTTOP
    if bottom:
        return HTBOTTOM
    return HTCLIENT


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


def get_monitor_work_rect_px(hwnd: int) -> tuple[int, int, int, int] | None:
    """Return active monitor's rcWork (left, top, right, bottom) in physical Win32 pixels."""
    if sys.platform != "win32" or not hwnd:
        return None
    try:
        user32 = ctypes.windll.user32
        user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        user32.MonitorFromWindow.restype = wintypes.HMONITOR
        user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(_MONITORINFO)]
        user32.GetMonitorInfoW.restype = wintypes.BOOL
        hmon = user32.MonitorFromWindow(wintypes.HWND(int(hwnd)), MONITOR_DEFAULTTONEAREST)
        if not hmon:
            return None
        info = _MONITORINFO()
        info.cbSize = ctypes.sizeof(_MONITORINFO)
        if not user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            return None
        r = info.rcWork
        return (int(r.left), int(r.top), int(r.right), int(r.bottom))
    except Exception:
        return None


def get_client_screen_rect_px(hwnd: int) -> tuple[int, int, int, int] | None:
    """Return a window's client area in physical screen pixels (left, top, right, bottom)."""
    if sys.platform != "win32" or not hwnd:
        return None
    try:
        user32 = ctypes.windll.user32
        h = wintypes.HWND(int(hwnd))
        crect = wintypes.RECT()
        if not user32.GetClientRect(h, ctypes.byref(crect)):
            return None
        tl = wintypes.POINT(crect.left, crect.top)
        br = wintypes.POINT(crect.right, crect.bottom)
        if not user32.ClientToScreen(h, ctypes.byref(tl)) or not user32.ClientToScreen(h, ctypes.byref(br)):
            return None
        return (int(tl.x), int(tl.y), int(br.x), int(br.y))
    except Exception:
        return None


def apply_aspect_ratio_to_rect(
    edge: int,
    left: int,
    top: int,
    right: int,
    bottom: int,
    aspect: float,
    *,
    min_w_px: int,
    max_w_px: int,
    bounds_px: tuple[int, int, int, int] | None = None,
    border_px: int = 0,
) -> tuple[int, int, int, int]:
    """Adjust a Win32 WM_SIZING rect strictly in physical pixels with fixed opposite anchor.

    Anchors:
    - WMSZ_BOTTOM / WMSZ_BOTTOMRIGHT / WMSZ_RIGHT: top-left (left, top) fixed.
    - WMSZ_TOP / WMSZ_TOPRIGHT: bottom-left (left, bottom) fixed.
    - WMSZ_LEFT / WMSZ_BOTTOMLEFT: top-right (right, top) fixed.
    - WMSZ_TOPLEFT: bottom-right (right, bottom) fixed.
    """
    eff_aspect = aspect if aspect > 0.0 else PIP_DEFAULT_ASPECT
    b_px = max(0, int(border_px))
    eff_min_inner_w = max(100, int(min_w_px) - b_px)
    eff_max_inner_w = max(eff_min_inner_w, int(max_w_px) - b_px)

    # Cap max width proportionally so the non-anchored edge never leaves bounds_px.
    if bounds_px is not None:
        bl, bt, br, bb = bounds_px
        if edge in (WMSZ_BOTTOM, WMSZ_BOTTOMRIGHT, WMSZ_RIGHT):
            avail_w = br - left
            avail_h = bb - top
        elif edge in (WMSZ_TOP, WMSZ_TOPRIGHT):
            avail_w = br - left
            avail_h = bottom - bt
        elif edge in (WMSZ_LEFT, WMSZ_BOTTOMLEFT):
            avail_w = right - bl
            avail_h = bb - top
        else:  # WMSZ_TOPLEFT
            avail_w = right - bl
            avail_h = bottom - bt

        avail_inner_w = max(0, avail_w - b_px)
        avail_inner_h = max(0, avail_h - b_px)
        cap_from_w = avail_inner_w
        cap_from_h = int(avail_inner_h * eff_aspect)
        eff_max_inner_w = min(eff_max_inner_w, cap_from_w, cap_from_h)
        if eff_max_inner_w < eff_min_inner_w:
            eff_min_inner_w = max(1, eff_max_inner_w)

    cur_w = max(1, right - left)
    cur_h = max(1, bottom - top)

    if edge in (WMSZ_TOP, WMSZ_BOTTOM):
        desired_inner_w = int(round((cur_h - b_px) * eff_aspect))
    else:
        desired_inner_w = cur_w - b_px

    inner_w = max(eff_min_inner_w, min(desired_inner_w, eff_max_inner_w))
    inner_h = max(1, int(round(inner_w / eff_aspect)))
    outer_w = inner_w + b_px
    outer_h = inner_h + b_px

    if edge in (WMSZ_BOTTOM, WMSZ_BOTTOMRIGHT, WMSZ_RIGHT):
        return (left, top, left + outer_w, top + outer_h)
    if edge in (WMSZ_TOP, WMSZ_TOPRIGHT):
        return (left, bottom - outer_h, left + outer_w, bottom)
    if edge in (WMSZ_LEFT, WMSZ_BOTTOMLEFT):
        return (right - outer_w, top, right, top + outer_h)
    # WMSZ_TOPLEFT
    return (right - outer_w, bottom - outer_h, right, bottom)


def _unpack_lparam_point(lparam: int) -> tuple[int, int]:
    """Unpack signed 16-bit screen (x, y) from Win32 WM_NCHITTEST lParam."""
    x = ctypes.c_short(lparam & 0xFFFF).value
    y = ctypes.c_short((lparam >> 16) & 0xFFFF).value
    return int(x), int(y)


def handle_pip_wm_nchittest(
    hwnd: int,
    widget: QWidget,
    lparam: int,
    interactive_widgets: tuple[QWidget | None, ...],
    border: int = PIP_RESIZE_BORDER,
) -> tuple[bool, int]:
    """Handle Win32 WM_NCHITTEST for frameless PiP resizing, yielding over buttons."""
    if sys.platform != "win32" or not hwnd:
        return False, 0
    sx, sy = _unpack_lparam_point(int(lparam))
    # Use Win32 physical client coords so edge thickness stays crisp at any DPI
    user32 = ctypes.windll.user32
    pt = wintypes.POINT(sx, sy)
    crect = wintypes.RECT()
    if not user32.GetClientRect(wintypes.HWND(int(hwnd)), ctypes.byref(crect)):
        return False, 0
    if not user32.ScreenToClient(wintypes.HWND(int(hwnd)), ctypes.byref(pt)):
        return False, 0

    # Yield to HTCLIENT when hovering any interactive button (Play/Pause, Expand, Close)
    dpr = float(widget.devicePixelRatioF() or 1.0)
    gpos = QPoint(int(round(sx / dpr)), int(round(sy / dpr)))
    for w in interactive_widgets:
        if w is not None and w.isVisible():
            w_rect = QRect(w.mapToGlobal(QPoint(0, 0)), w.size())
            if w_rect.contains(gpos):
                return True, HTCLIENT

    scaled_border = max(6, int(round(border * dpr)))
    code = compute_nchittest_code(
        pt.x,
        pt.y,
        crect.right - crect.left,
        crect.bottom - crect.top,
        border=scaled_border,
    )
    if code != HTCLIENT:
        return True, code
    return False, 0


def handle_pip_wm_sizing(
    wparam: int,
    lparam: int,
    aspect: float,
    *,
    min_w_px: int,
    max_w_px: int,
    bounds_px: tuple[int, int, int, int] | None = None,
    border_px: int = 0,
) -> bool:
    """Lock Win32 WM_SIZING RECT in place to preserve the video's aspect ratio."""
    if sys.platform != "win32" or not lparam:
        return False
    rect = wintypes.RECT.from_address(int(lparam))
    nl, nt, nr, nb = apply_aspect_ratio_to_rect(
        int(wparam),
        rect.left,
        rect.top,
        rect.right,
        rect.bottom,
        aspect,
        min_w_px=min_w_px,
        max_w_px=max_w_px,
        bounds_px=bounds_px,
        border_px=border_px,
    )
    rect.left = nl
    rect.top = nt
    rect.right = nr
    rect.bottom = nb
    return True


class PipWindow(QWidget):
    """Standalone frameless top-level window for smooth automatic in-app PiP.

    Owned by MainWindow via GWLP_HWNDPARENT (never HWND_TOPMOST) so it stays
    strictly above VeloPlay, hides/minimizes with VeloPlay, and uses the exact
    same OS-composited move/resize path as manual desktop PiP.
    """

    geometry_changed = Signal()
    sizemove_started = Signal()
    sizemove_finished = Signal()
    live_rect_changed = Signal()
    close_requested = Signal()

    def __init__(
        self,
        owner_window: QWidget,
        *,
        aspect_provider: Callable[[], float] | None = None,
        interactive_widgets_provider: Callable[[], tuple[QWidget | None, ...]] | None = None,
        max_width_provider: Callable[[], int] | None = None,
    ) -> None:
        super().__init__(
            owner_window,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint,
        )
        self.setObjectName("pipWindow")
        self.setStyleSheet(
            "QWidget#pipWindow { border: 1px solid #1E88E5; background-color: #0B0D11; }"
        )
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setMinimumSize(PIP_MIN_WIDTH, 146)
        self._owner_window = owner_window
        self._mode: str = "auto"  # "auto" (owned, non-topmost) | "manual" (standalone, topmost)
        self._aspect_provider = aspect_provider
        self._interactive_widgets_provider = interactive_widgets_provider
        self._max_width_provider = max_width_provider
        self._suppress_geometry_signal = False
        self._in_native_sizemove = False
        self._allow_close = False

        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(1, 1, 1, 1)
        self._layout.setSpacing(0)

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def is_manual_mode(self) -> bool:
        return self._mode == "manual"

    @property
    def owner_window(self) -> QWidget:
        return self._owner_window

    def set_mode(self, mode: str) -> None:
        """Switch between 'auto' (owned non-topmost) and 'manual' (standalone topmost)."""
        self._mode = "manual" if mode == "manual" else "auto"
        self.sync_ownership()

    def apply_accent_color(self, hex_color: str) -> None:
        """Update the PiP window's 1px border color live when accent changes."""
        color = (hex_color or "#1E88E5").strip()
        self.setStyleSheet(
            f"QWidget#pipWindow {{ border: 1px solid {color}; background-color: #0B0D11; }}"
        )

    def set_suppress_geometry_signal(self, suppress: bool) -> None:
        self._suppress_geometry_signal = bool(suppress)

    def attach_player_view(self, player_view: QWidget) -> None:
        """Mount PlayerView inside this top-level PiP window while preserving MpvSurface HWND."""
        if player_view.parentWidget() is not self:
            self._layout.addWidget(player_view)
        if not player_view.isVisible():
            player_view.show()

    def detach_player_view(self, player_view: QWidget, target_parent: QWidget) -> None:
        """Return PlayerView smoothly back to MainWindow's central host."""
        self._layout.removeWidget(player_view)
        player_view.setParent(target_parent)

    def sync_ownership(self, *, force_topmost: bool | None = None) -> None:
        """Apply GWLP_HWNDPARENT, topmost state, and WS_THICKFRAME for the active mode."""
        want_topmost = self.is_manual_mode if force_topmost is None else bool(force_topmost)
        owner_hwnd = 0 if want_topmost else int(self._owner_window.winId())
        set_pip_window_ownership(int(self.winId()), owner_hwnd, topmost=want_topmost)

    def start_edge_resize(self, edges: Qt.Edge) -> bool:
        """Cross-platform fallback delegating edge/corner resize to the OS window manager."""
        handle = self.windowHandle()
        if handle is not None:
            return bool(handle.startSystemResize(edges))
        return False

    def _current_aspect(self) -> float:
        if self._aspect_provider is not None:
            return float(self._aspect_provider() or PIP_DEFAULT_ASPECT)
        return PIP_DEFAULT_ASPECT

    def _current_max_width(self) -> int:
        if self._max_width_provider is not None:
            return max(PIP_MIN_WIDTH, int(self._max_width_provider()))
        screen = QApplication.screenAt(self.geometry().center()) or QApplication.primaryScreen()
        if screen is not None:
            return max(PIP_MIN_WIDTH, int(screen.availableGeometry().width() * PIP_MAX_WIDTH_RATIO))
        return 1024

    def _interactive_widgets(self) -> tuple[QWidget | None, ...]:
        if self._interactive_widgets_provider is not None:
            return self._interactive_widgets_provider()
        return ()

    @property
    def in_native_sizemove(self) -> bool:
        return self._in_native_sizemove

    def _current_bounds_px(self) -> tuple[int, int, int, int] | None:
        if self._mode == "auto" and self._owner_window is not None:
            return get_client_screen_rect_px(int(self._owner_window.winId()))
        return get_monitor_work_rect_px(int(self.winId()))

    def nativeEvent(self, eventType, message):  # type: ignore[override]
        if sys.platform == "win32" and eventType in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            try:
                msg = wintypes.MSG.from_address(int(message))
                if msg.message == WM_NCCALCSIZE and int(msg.wParam) == 1:
                    # Keep WS_THICKFRAME for native smooth resize without drawing any caption/frame.
                    return True, 0
                if msg.message == WM_ENTERSIZEMOVE:
                    self._in_native_sizemove = True
                    self.sizemove_started.emit()
                    return False, 0
                if msg.message == WM_EXITSIZEMOVE:
                    self._in_native_sizemove = False
                    self._layout.setEnabled(True)
                    self._layout.activate()
                    self.sizemove_finished.emit()
                    return False, 0
                if msg.message == WM_NCHITTEST:
                    handled, code = handle_pip_wm_nchittest(
                        int(self.winId()),
                        self,
                        int(msg.lParam),
                        self._interactive_widgets(),
                        border=PIP_RESIZE_BORDER,
                    )
                    if handled:
                        return True, code
                elif msg.message == WM_SIZING:
                    if self._layout.isEnabled():
                        # Freeze layout during live resize so MpvSurface resizes only on coalesced ticks.
                        self._layout.setEnabled(False)
                    dpr = float(self.devicePixelRatioF() or 1.0)
                    min_w_px = int(round(PIP_MIN_WIDTH * dpr))
                    max_w_px = int(round(self._current_max_width() * dpr))
                    border_px = int(round(2 * dpr))
                    if handle_pip_wm_sizing(
                        int(msg.wParam),
                        int(msg.lParam),
                        self._current_aspect(),
                        min_w_px=min_w_px,
                        max_w_px=max_w_px,
                        bounds_px=self._current_bounds_px(),
                        border_px=border_px,
                    ):
                        return True, 1
            except Exception:
                pass
        return super().nativeEvent(eventType, message)

    def moveEvent(self, event) -> None:  # type: ignore[override]
        super().moveEvent(event)
        if self._suppress_geometry_signal or not self.isVisible():
            return
        if self._in_native_sizemove:
            self.live_rect_changed.emit()
        else:
            self.geometry_changed.emit()

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        if self._suppress_geometry_signal or not self.isVisible():
            return
        if self._in_native_sizemove:
            self.live_rect_changed.emit()
        else:
            self.geometry_changed.emit()

    def closeEvent(self, event) -> None:  # type: ignore[override]
        if self._allow_close:
            super().closeEvent(event)
            return
        event.ignore()
        self.close_requested.emit()

    def shutdown(self) -> None:
        self._allow_close = True
        self.close()
