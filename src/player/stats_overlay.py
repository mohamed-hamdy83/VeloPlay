"""Non-activating translucent Player HUD overlays ('Stats for Nerds' & 2.0x speed pill).

Uses the same GWLP_HWNDPARENT Qt.Tool overlay pattern as FloatingOverlayBar:
never sets HWND_TOPMOST in normal playback mode, never steals focus, and passes
mouse events straight through to the video surface.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QPoint, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from src.win32_utils import ensure_overlay_zorder

STATS_REFRESH_MS = 500  # ~2 Hz while visible


def _format_bitrate(bps: float) -> str:
    if not bps or bps <= 0:
        return "—"
    if bps >= 1_000_000.0:
        return f"{bps / 1_000_000.0:.2f} Mbps"
    return f"{bps / 1_000.0:.0f} kbps"


def _format_sample_rate(hz: int) -> str:
    if not hz or hz <= 0:
        return "—"
    if hz % 1000 == 0:
        return f"{hz // 1000} kHz"
    return f"{hz / 1000.0:.1f} kHz"


class SpeedHoldPill(QWidget):
    """Compact translucent '2.0x ▸▸' OSD pill shown while holding Space for 2.0x speed."""

    def __init__(self, owner_window: QWidget) -> None:
        super().__init__(
            owner_window,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.NoDropShadowWindowHint,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._owner_window = owner_window

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.card = QFrame(self)
        self.card.setObjectName("speedHoldPill")
        self.card.setStyleSheet(
            "QFrame#speedHoldPill {"
            "  background-color: rgba(15, 18, 24, 218);"
            "  border: 1px solid rgba(30, 136, 229, 190);"
            "  border-radius: 16px;"
            "}"
        )
        outer.addWidget(self.card)

        inner = QVBoxLayout(self.card)
        inner.setContentsMargins(16, 6, 16, 6)
        inner.setSpacing(0)

        self.label = QLabel("2.0x ▸▸")
        self.label.setStyleSheet(
            "color: #F0F4F8;"
            "font-family: 'Segoe UI Variable', 'Segoe UI', sans-serif;"
            "font-size: 13px;"
            "font-weight: 700;"
            "background: transparent;"
            "border: none;"
        )
        self.label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        inner.addWidget(self.label)
        self.adjustSize()

    def set_text(self, text: str) -> None:
        self.label.setText(text)
        self.adjustSize()

    def show_centered_near_top(self, surface: QWidget, top_offset: int = 24) -> None:
        self.adjustSize()
        tl = surface.mapToGlobal(QPoint(0, 0))
        x = tl.x() + (surface.width() - self.width()) // 2
        y = tl.y() + max(8, top_offset)
        self.move(x, y)
        if not self.isVisible():
            self.show()
        self.raise_above_owner()

    def show_centered(self, surface: QWidget) -> None:
        self.adjustSize()
        tl = surface.mapToGlobal(QPoint(0, 0))
        x = tl.x() + (surface.width() - self.width()) // 2
        y = tl.y() + (surface.height() - self.height()) // 2
        self.move(x, y)
        if not self.isVisible():
            self.show()
        self.raise_above_owner()

    def raise_above_owner(self) -> None:
        if self._owner_window is not None:
            ensure_overlay_zorder(
                int(self.winId()),
                int(self._owner_window.winId()),
                force_topmost=False,
            )


class SkipIntroPill(QWidget):
    """Contextual clickable floating 'Skip Intro' / 'Skip Credits' pill above the bottom-right OSD."""

    clicked = Signal()

    def __init__(self, owner_window: QWidget) -> None:
        super().__init__(
            owner_window,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.NoDropShadowWindowHint,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self._owner_window = owner_window

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.button = QPushButton("Skip Intro ▸▸", self)
        self.button.setObjectName("skipIntroPillBtn")
        self.button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.button.setToolTip("Skip Intro (Tab)")
        self.button.setStyleSheet(
            "QPushButton#skipIntroPillBtn {"
            "  background-color: rgba(18, 22, 30, 226);"
            "  color: #F0F4F8;"
            "  border: 1.5px solid rgba(30, 136, 229, 220);"
            "  border-radius: 17px;"
            "  padding: 7px 16px;"
            "  font-family: 'Segoe UI Variable', 'Segoe UI', sans-serif;"
            "  font-size: 13px;"
            "  font-weight: 700;"
            "}"
            "QPushButton#skipIntroPillBtn:hover {"
            "  background-color: rgba(0, 120, 212, 235);"
            "  border-color: #64B5F6;"
            "  color: #FFFFFF;"
            "}"
            "QPushButton#skipIntroPillBtn:pressed {"
            "  background-color: rgba(0, 102, 184, 245);"
            "}"
        )
        self.button.clicked.connect(self.clicked.emit)
        outer.addWidget(self.button)
        self.adjustSize()

    def set_label(self, label: str) -> None:
        clean = str(label or "Skip Intro").strip()
        self.button.setText(f"{clean} ▸▸")
        self.button.setToolTip(f"{clean} (Tab)")
        self.adjustSize()

    def position_above_bottom_right(
        self,
        surface: QWidget,
        *,
        right_margin: int = 20,
        bottom_offset: int = 22,
    ) -> None:
        self.adjustSize()
        tl = surface.mapToGlobal(QPoint(0, 0))
        x = tl.x() + surface.width() - self.width() - max(8, right_margin)
        y = tl.y() + surface.height() - self.height() - max(8, bottom_offset)
        if self.pos() != QPoint(x, y):
            self.move(x, y)
        if self.isVisible():
            self.raise_above_owner()

    def show_above_bottom_right(
        self,
        surface: QWidget,
        *,
        label: str,
        right_margin: int = 20,
        bottom_offset: int = 22,
    ) -> None:
        self.set_label(label)
        self.position_above_bottom_right(
            surface, right_margin=right_margin, bottom_offset=bottom_offset
        )
        if not self.isVisible():
            self.show()
        self.raise_above_owner()

    def hide_pill(self) -> None:
        if self.isVisible():
            self.hide()

    def raise_above_owner(self) -> None:
        if self._owner_window is not None:
            ensure_overlay_zorder(
                int(self.winId()),
                int(self._owner_window.winId()),
                force_topmost=False,
            )


class StatsOverlay(QWidget):
    """Toggleable translucent 'Stats for Nerds' HUD (I key) refreshing at ~2 Hz."""

    def __init__(
        self,
        owner_window: QWidget,
        stats_provider: Callable[[], dict[str, Any]],
    ) -> None:
        super().__init__(
            owner_window,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.NoDropShadowWindowHint,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._owner_window = owner_window
        self._stats_provider = stats_provider
        self._refresh_count = 0

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.card = QFrame(self)
        self.card.setObjectName("statsHudCard")
        self.card.setStyleSheet(
            "QFrame#statsHudCard {"
            "  background-color: rgba(12, 15, 20, 212);"
            "  border: 1px solid rgba(56, 65, 82, 220);"
            "  border-radius: 8px;"
            "}"
            "QFrame#statsHudCard QLabel {"
            "  background: transparent;"
            "  border: none;"
            "  font-family: 'Cascadia Mono', 'Consolas', monospace;"
            "  font-size: 11px;"
            "}"
        )
        outer.addWidget(self.card)

        card_layout = QVBoxLayout(self.card)
        card_layout.setContentsMargins(12, 10, 12, 10)
        card_layout.setSpacing(5)

        title = QLabel("Stats for Nerds  (I to hide)")
        title.setStyleSheet(
            "color: #64B5F6; font-weight: 700; font-size: 11px; "
            "font-family: 'Segoe UI Variable', 'Segoe UI', sans-serif;"
        )
        card_layout.addWidget(title)

        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(2)

        self._rows: dict[str, QLabel] = {}
        fields = (
            ("video_codec", "Video Codec"),
            ("resolution", "Resolution"),
            ("fps", "FPS"),
            ("bitrate", "Video Bitrate"),
            ("dropped", "Dropped Frames"),
            ("hwdec", "HW Decoder"),
            ("pix_color", "Pixel / Color"),
            ("hdr", "HDR Status"),
            ("audio", "Audio"),
            ("af", "Audio Filters"),
        )
        for row_idx, (key, caption) in enumerate(fields):
            k_lbl = QLabel(caption)
            k_lbl.setStyleSheet("color: #8B97A8;")
            v_lbl = QLabel("—")
            v_lbl.setStyleSheet("color: #F0F4F8;")
            v_lbl.setMinimumWidth(180)
            self._rows[key] = v_lbl
            grid.addWidget(k_lbl, row_idx, 0)
            grid.addWidget(v_lbl, row_idx, 1)

        card_layout.addLayout(grid)
        self.setMinimumWidth(310)
        self.adjustSize()

        self._timer = QTimer(self)
        self._timer.setInterval(STATS_REFRESH_MS)
        self._timer.timeout.connect(self.refresh)

    @property
    def refresh_timer(self) -> QTimer:
        return self._timer

    @property
    def refresh_count(self) -> int:
        return self._refresh_count

    def row_text(self, key: str) -> str:
        lbl = self._rows.get(key)
        return lbl.text() if lbl is not None else ""

    def show_at_top_left(self, surface: QWidget, left_offset: int = 16, top_offset: int = 72) -> None:
        self.refresh()
        self.reposition(surface, left_offset=left_offset, top_offset=top_offset)
        if not self.isVisible():
            self.show()
        self._timer.start()
        self.raise_above_owner()

    def reposition(self, surface: QWidget, left_offset: int = 16, top_offset: int = 72) -> None:
        self.adjustSize()
        tl = surface.mapToGlobal(QPoint(0, 0))
        x = tl.x() + max(8, left_offset)
        y = tl.y() + max(8, top_offset)
        if self.pos() != QPoint(x, y):
            self.move(x, y)
        if self.isVisible():
            self.raise_above_owner()

    def hide_overlay(self) -> None:
        self._timer.stop()
        if self.isVisible():
            self.hide()

    def raise_above_owner(self) -> None:
        if self._owner_window is not None:
            ensure_overlay_zorder(
                int(self.winId()),
                int(self._owner_window.winId()),
                force_topmost=False,
            )

    def refresh(self) -> None:
        snap = self._stats_provider() or {}
        self._refresh_count += 1
        if not snap.get("initialized"):
            for lbl in self._rows.values():
                lbl.setText("—")
            return

        w = int(snap.get("width") or 0)
        h = int(snap.get("height") or 0)
        fps = float(snap.get("fps") or 0.0)
        dropped_vo = int(snap.get("dropped_frames") or 0)
        dropped_dec = int(snap.get("decoder_dropped_frames") or 0)
        hwdec = str(snap.get("hwdec_current") or "no")
        pix = str(snap.get("pixel_format") or "—")
        cspace = str(snap.get("color_space") or "—")
        hdr = str(snap.get("hdr_status") or "—")
        acodec = str(snap.get("audio_codec") or "—")
        ach = str(snap.get("audio_channels") or "—")
        sr = int(snap.get("sample_rate") or 0)
        af_list = snap.get("audio_filters") or []

        self._rows["video_codec"].setText(str(snap.get("video_codec") or "—"))
        self._rows["resolution"].setText(f"{w} × {h}" if w > 0 and h > 0 else "—")
        self._rows["fps"].setText(f"{fps:.3f}" if fps > 0 else "—")
        self._rows["bitrate"].setText(_format_bitrate(float(snap.get("video_bitrate") or 0.0)))
        self._rows["dropped"].setText(f"{dropped_vo} (dec: {dropped_dec})")
        self._rows["hwdec"].setText("no (software)" if hwdec == "no" else hwdec)
        self._rows["pix_color"].setText(f"{pix} / {cspace}")
        self._rows["hdr"].setText(hdr)

        audio_parts = [p for p in (acodec, ach, _format_sample_rate(sr) if sr > 0 else "") if p and p != "—"]
        self._rows["audio"].setText(" · ".join(audio_parts) if audio_parts else "—")
        self._rows["af"].setText(", ".join(str(x) for x in af_list) if af_list else "None")
        self.adjustSize()
