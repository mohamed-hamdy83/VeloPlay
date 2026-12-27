"""Upward-opening floating popups for Video Picture Adjustments and Audio Equalizer.

Built as frameless tool windows owned by MainWindow and synced via Win32
`ensure_overlay_zorder` (without HWND_TOPMOST) so they always remain cleanly
above libmpv's embedded child HWND without floating over unrelated apps.
"""

from __future__ import annotations

from PySide6.QtCore import QPoint, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QKeyEvent, QMouseEvent, QPainter, QPen, QWheelEvent
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from src.player.adjustments import (
    EQ_BAND_FREQUENCIES,
    EQ_BAND_LABELS,
    EQ_GAIN_MAX,
    EQ_GAIN_MIN,
    EQ_PRESET_NAMES,
    NIGHT_MODE_ADJUSTMENTS,
    VIDEO_ADJ_MAX,
    VIDEO_ADJ_MIN,
    AudioEqualizer,
    VideoAdjustments,
)
from src.theme import ACCENT_BLUE, ACCENT_BLUE_LIGHT, TEXT_MUTED, WARNING_AMBER
from src.win32_utils import ensure_overlay_zorder


class BipolarSlider(QSlider):
    """Horizontal slider centered at 0 with click-to-set, wheel adjust, and double-click reset."""

    def __init__(
        self,
        minimum: int = VIDEO_ADJ_MIN,
        maximum: int = VIDEO_ADJ_MAX,
        wheel_step: int = 5,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.setRange(minimum, maximum)
        self.setValue(0)
        self.setFixedHeight(22)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._wheel_step = max(1, int(wheel_step))
        self._hovered = False

    def _x_to_value(self, x: float) -> int:
        pad = 8.0
        usable = max(1.0, self.width() - pad * 2)
        ratio = max(0.0, min(1.0, (x - pad) / usable))
        return int(round(self.minimum() + ratio * (self.maximum() - self.minimum())))

    def _value_to_x(self, value: float) -> float:
        pad = 8.0
        usable = max(1.0, self.width() - pad * 2)
        span = max(1.0, float(self.maximum() - self.minimum()))
        ratio = max(0.0, min(1.0, (value - self.minimum()) / span))
        return pad + ratio * usable

    def enterEvent(self, event) -> None:  # type: ignore[override]
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # type: ignore[override]
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            self.setSliderDown(True)
            self.setValue(self._x_to_value(event.position().x()))
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if self.isSliderDown():
            self.setValue(self._x_to_value(event.position().x()))
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton and self.isSliderDown():
            self.setValue(self._x_to_value(event.position().x()))
            self.setSliderDown(False)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            self.setValue(0)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:  # type: ignore[override]
        delta = event.angleDelta().y()
        if delta != 0:
            step = self._wheel_step if delta > 0 else -self._wheel_step
            self.setValue(max(self.minimum(), min(self.maximum(), self.value() + step)))
        event.accept()

    def paintEvent(self, _event) -> None:  # type: ignore[override]
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        cy = self.height() / 2.0
        pad = 8.0
        track_h = 4.0
        track_w = max(1.0, self.width() - pad * 2)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 48))
        p.drawRoundedRect(QRectF(pad, cy - track_h / 2.0, track_w, track_h), 2.0, 2.0)

        x_zero = self._value_to_x(0)
        x_val = self._value_to_x(self.value())
        if abs(x_val - x_zero) > 0.5:
            left = min(x_zero, x_val)
            width = abs(x_val - x_zero)
            fill_color = QColor(ACCENT_BLUE_LIGHT) if self.value() >= 0 else QColor("#64B5F6")
            p.setBrush(fill_color)
            p.drawRoundedRect(QRectF(left, cy - track_h / 2.0, width, track_h), 2.0, 2.0)

        # Center detent tick
        p.setPen(QPen(QColor(255, 255, 255, 115), 1.0))
        p.drawLine(int(round(x_zero)), int(cy - 6), int(round(x_zero)), int(cy + 6))

        # Thumb
        r = 6.5 if (self._hovered or self.isSliderDown()) else 5.5
        p.setPen(QPen(QColor(ACCENT_BLUE if self.value() != 0 else "#4F5A6B"), 1.8))
        p.setBrush(QColor("#FFFFFF"))
        p.drawEllipse(QRectF(x_val - r, cy - r, r * 2, r * 2))
        p.end()


class EqualizerBandSlider(QSlider):
    """Vertical bipolar EQ band slider centered at 0 dB."""

    def __init__(
        self,
        minimum: int = EQ_GAIN_MIN,
        maximum: int = EQ_GAIN_MAX,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(Qt.Orientation.Vertical, parent)
        self.setRange(minimum, maximum)
        self.setValue(0)
        self.setFixedSize(26, 132)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._hovered = False

    def _y_to_value(self, y: float) -> int:
        pad = 9.0
        usable = max(1.0, self.height() - pad * 2)
        ratio = max(0.0, min(1.0, 1.0 - ((y - pad) / usable)))
        return int(round(self.minimum() + ratio * (self.maximum() - self.minimum())))

    def _value_to_y(self, value: float) -> float:
        pad = 9.0
        usable = max(1.0, self.height() - pad * 2)
        span = max(1.0, float(self.maximum() - self.minimum()))
        ratio = max(0.0, min(1.0, (value - self.minimum()) / span))
        return pad + (1.0 - ratio) * usable

    def enterEvent(self, event) -> None:  # type: ignore[override]
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # type: ignore[override]
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            self.setSliderDown(True)
            self.setValue(self._y_to_value(event.position().y()))
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if self.isSliderDown():
            self.setValue(self._y_to_value(event.position().y()))
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton and self.isSliderDown():
            self.setValue(self._y_to_value(event.position().y()))
            self.setSliderDown(False)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            self.setValue(0)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:  # type: ignore[override]
        delta = event.angleDelta().y()
        if delta != 0:
            step = 1 if delta > 0 else -1
            self.setValue(max(self.minimum(), min(self.maximum(), self.value() + step)))
        event.accept()

    def paintEvent(self, _event) -> None:  # type: ignore[override]
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        cx = self.width() / 2.0
        pad = 9.0
        track_w = 4.0
        track_h = max(1.0, self.height() - pad * 2)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 44))
        p.drawRoundedRect(QRectF(cx - track_w / 2.0, pad, track_w, track_h), 2.0, 2.0)

        y_zero = self._value_to_y(0)
        y_val = self._value_to_y(self.value())
        if abs(y_val - y_zero) > 0.5:
            top = min(y_zero, y_val)
            height = abs(y_val - y_zero)
            color = QColor(ACCENT_BLUE_LIGHT) if self.value() > 0 else QColor("#64B5F6")
            if self.value() >= 6:
                color = QColor(WARNING_AMBER)
            p.setBrush(color)
            p.drawRoundedRect(QRectF(cx - track_w / 2.0, top, track_w, height), 2.0, 2.0)

        # Center 0 dB line
        p.setPen(QPen(QColor(255, 255, 255, 110), 1.0))
        p.drawLine(int(cx - 8), int(round(y_zero)), int(cx + 8), int(round(y_zero)))

        # Thumb
        r = 6.0 if (self._hovered or self.isSliderDown()) else 5.2
        accent = WARNING_AMBER if self.value() >= 6 else (ACCENT_BLUE if self.value() != 0 else "#4F5A6B")
        p.setPen(QPen(QColor(accent), 1.8))
        p.setBrush(QColor("#FFFFFF"))
        p.drawEllipse(QRectF(cx - r, y_val - r, r * 2, r * 2))
        p.end()


class OverlayPopup(QWidget):
    """Base upward-opening floating popup synced above libmpv's native HWND."""

    closed = Signal()

    def __init__(self, owner_window: QWidget, title: str) -> None:
        super().__init__(
            owner_window,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self._owner_window = owner_window
        self._anchor_widget: QWidget | None = None
        self._open_direction = "above"

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.card = QFrame(self)
        self.card.setObjectName("popupCard")
        outer.addWidget(self.card)

        self._card_layout = QVBoxLayout(self.card)
        self._card_layout.setContentsMargins(16, 12, 16, 14)
        self._card_layout.setSpacing(10)

        # Shared header bar
        self.header_layout = QHBoxLayout()
        self.header_layout.setContentsMargins(0, 0, 0, 0)
        self.header_layout.setSpacing(8)

        self.title_label = QLabel(title)
        self.title_label.setObjectName("popupHeaderTitle")
        self.header_layout.addWidget(self.title_label)
        self.header_layout.addStretch(1)

        self.close_btn = QPushButton("×")
        self.close_btn.setObjectName("popupCloseBtn")
        self.close_btn.setFixedSize(24, 24)
        self.close_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_btn.setToolTip("Close (Esc)")
        self.close_btn.clicked.connect(self.dismiss)
        self.header_layout.addWidget(self.close_btn)

        self._card_layout.addLayout(self.header_layout)

    @property
    def anchor_widget(self) -> QWidget | None:
        return self._anchor_widget

    def reposition(
        self,
        anchor_widget: QWidget | None = None,
        *,
        direction: str | None = None,
    ) -> None:
        """Position the popup strictly above or below anchor_widget, clamped to screen bounds."""
        anchor = anchor_widget or self._anchor_widget
        if anchor is None:
            return
        self._anchor_widget = anchor
        if direction in ("above", "below"):
            self._open_direction = direction
        self.adjustSize()
        hint = self.sizeHint()
        popup_w = max(self.minimumWidth(), hint.width())
        popup_h = max(self.minimumHeight(), hint.height())

        anchor_top_left = anchor.mapToGlobal(QPoint(0, 0))
        anchor_center_x = anchor_top_left.x() + anchor.width() // 2
        x = anchor_center_x - popup_w // 2
        if self._open_direction == "below":
            y = anchor_top_left.y() + anchor.height() + 10
        else:
            y = anchor_top_left.y() - popup_h - 10

        owner = self._owner_window
        if owner is not None and owner.isVisible():
            win_tl = owner.mapToGlobal(QPoint(0, 0))
            win_br = owner.mapToGlobal(QPoint(owner.width(), owner.height()))
            if owner.width() >= popup_w + 16:
                x = max(win_tl.x() + 10, min(x, win_br.x() - popup_w - 10))
            if owner.height() >= popup_h + 16:
                y = max(win_tl.y() + 10, min(y, win_br.y() - popup_h - 10))

        screen = QApplication.screenAt(anchor_top_left) or QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            x = max(avail.left() + 8, min(x, avail.right() - popup_w - 8))
            y = max(avail.top() + 8, min(y, avail.bottom() - popup_h - 8))

        self.setGeometry(x, y, popup_w, popup_h)
        if self.isVisible():
            self.raise_above_owner()

    def raise_above_owner(self) -> None:
        if self._owner_window is not None:
            ensure_overlay_zorder(int(self.winId()), int(self._owner_window.winId()))

    def open_above(self, anchor_widget: QWidget) -> None:
        self._anchor_widget = anchor_widget
        self.reposition(anchor_widget, direction="above")
        if not self.isVisible():
            self.show()
        self.raise_above_owner()

    def open_below(self, anchor_widget: QWidget) -> None:
        self._anchor_widget = anchor_widget
        self.reposition(anchor_widget, direction="below")
        if not self.isVisible():
            self.show()
        self.raise_above_owner()

    def dismiss(self) -> None:
        if self.isVisible():
            self.hide()
            self.closed.emit()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # type: ignore[override]
        if event.key() == Qt.Key.Key_Escape:
            self.dismiss()
            event.accept()
            return
        super().keyPressEvent(event)


class VideoAdjustmentsPopup(OverlayPopup):
    """Upward-opening popup for Brightness, Contrast, Saturation, Gamma, and Night Mode."""

    adjustments_changed = Signal(object)  # VideoAdjustments

    def __init__(self, owner_window: QWidget, initial: VideoAdjustments | None = None) -> None:
        super().__init__(owner_window, "Video Picture Adjustments")
        self.setMinimumWidth(340)
        self._updating = False
        self._sliders: dict[str, BipolarSlider] = {}
        self._value_labels: dict[str, QLabel] = {}

        grid = QGridLayout()
        grid.setContentsMargins(0, 2, 0, 2)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)

        rows = (
            ("brightness", "Brightness"),
            ("contrast", "Contrast"),
            ("saturation", "Saturation"),
            ("gamma", "Gamma"),
        )
        for row_idx, (field, label_text) in enumerate(rows):
            lbl = QLabel(label_text)
            lbl.setObjectName("mutedLabel")
            lbl.setMinimumWidth(68)

            slider = BipolarSlider(VIDEO_ADJ_MIN, VIDEO_ADJ_MAX, wheel_step=5)
            slider.setToolTip(f"{label_text} (double-click to reset to 0)")
            slider.valueChanged.connect(lambda _val, f=field: self._on_slider_changed(f))

            val_lbl = QLabel("0")
            val_lbl.setObjectName("timeLabel")
            val_lbl.setFixedWidth(36)
            val_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

            self._sliders[field] = slider
            self._value_labels[field] = val_lbl
            grid.addWidget(lbl, row_idx, 0)
            grid.addWidget(slider, row_idx, 1)
            grid.addWidget(val_lbl, row_idx, 2)

        grid.setColumnStretch(1, 1)
        self._card_layout.addLayout(grid)

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet("color: #2A2F38; background-color: #2A2F38; max-height: 1px;")
        self._card_layout.addWidget(sep)

        footer = QHBoxLayout()
        footer.setContentsMargins(0, 0, 0, 0)
        footer.setSpacing(8)

        self.night_btn = QPushButton("Night Mode")
        self.night_btn.setObjectName("segmentBtn")
        self.night_btn.setCheckable(True)
        self.night_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.night_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.night_btn.setToolTip("Apply Night Mode preset (softer contrast/brightness, lifted gamma)")
        self.night_btn.clicked.connect(self._on_night_mode_clicked)

        self.reset_btn = QPushButton("Reset")
        self.reset_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.reset_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.reset_btn.clicked.connect(self._on_reset_clicked)

        footer.addWidget(self.night_btn)
        footer.addStretch(1)
        footer.addWidget(self.reset_btn)
        self._card_layout.addLayout(footer)

        self.set_adjustments(initial or VideoAdjustments(), emit_signal=False)

    def current_adjustments(self) -> VideoAdjustments:
        return VideoAdjustments(
            brightness=self._sliders["brightness"].value(),
            contrast=self._sliders["contrast"].value(),
            saturation=self._sliders["saturation"].value(),
            gamma=self._sliders["gamma"].value(),
        ).normalized()

    def set_adjustments(self, adj: VideoAdjustments, *, emit_signal: bool = False) -> None:
        norm = adj.normalized()
        self._updating = True
        try:
            for field, val in norm.to_mpv_properties().items():
                self._sliders[field].setValue(val)
                self._value_labels[field].setText(f"{val:+d}" if val != 0 else "0")
            self._sync_footer_state(norm)
        finally:
            self._updating = False
        if emit_signal:
            self.adjustments_changed.emit(norm)

    def _sync_footer_state(self, adj: VideoAdjustments) -> None:
        self.night_btn.setChecked(adj.is_night_mode)
        self.reset_btn.setEnabled(not adj.is_default)

    def _on_slider_changed(self, _field: str) -> None:
        if self._updating:
            return
        cur = self.current_adjustments()
        for field, val in cur.to_mpv_properties().items():
            self._value_labels[field].setText(f"{val:+d}" if val != 0 else "0")
        self._sync_footer_state(cur)
        self.adjustments_changed.emit(cur)

    def _on_night_mode_clicked(self) -> None:
        target = VideoAdjustments() if self.current_adjustments().is_night_mode else NIGHT_MODE_ADJUSTMENTS
        self.set_adjustments(target, emit_signal=True)

    def _on_reset_clicked(self) -> None:
        self.set_adjustments(VideoAdjustments(), emit_signal=True)


class AudioEqualizerPopup(OverlayPopup):
    """Upward-opening 10-band Audio Equalizer popup with presets, Reset, and Normalize Audio."""

    equalizer_changed = Signal(object)  # AudioEqualizer
    normalize_toggled = Signal(bool)

    def __init__(
        self,
        owner_window: QWidget,
        initial: AudioEqualizer | None = None,
        initial_normalize: bool = False,
    ) -> None:
        super().__init__(owner_window, "Audio Equalizer")
        self.setMinimumWidth(468)
        self._updating = False
        self._enabled = True
        self._normalize_enabled = bool(initial_normalize)
        self._sliders: list[EqualizerBandSlider] = []
        self._gain_labels: list[QLabel] = []
        self._preset_buttons: dict[str, QPushButton] = {}

        # Preset badge and On/Off bypass toggle in header
        self.preset_badge = QLabel("Flat")
        self.preset_badge.setObjectName("badgeRes")
        self.header_layout.insertWidget(1, self.preset_badge)

        self.enable_btn = QPushButton("On")
        self.enable_btn.setObjectName("segmentBtn")
        self.enable_btn.setCheckable(True)
        self.enable_btn.setChecked(True)
        self.enable_btn.setFixedWidth(48)
        self.enable_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.enable_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.enable_btn.setToolTip("Toggle Audio Equalizer On / Off (keeps custom band levels)")
        self.enable_btn.clicked.connect(self._on_enable_toggled)
        self.header_layout.insertWidget(2, self.enable_btn)

        # Preset selector pills in a compact 2-row grid
        preset_grid = QGridLayout()
        preset_grid.setContentsMargins(0, 0, 0, 0)
        preset_grid.setHorizontalSpacing(6)
        preset_grid.setVerticalSpacing(6)
        self._preset_group = QButtonGroup(self)
        self._preset_group.setExclusive(False)
        cols = 4
        for idx, name in enumerate(EQ_PRESET_NAMES):
            btn = QPushButton(name)
            btn.setObjectName("segmentBtn")
            btn.setCheckable(True)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _checked, preset=name: self._on_preset_clicked(preset))
            self._preset_buttons[name] = btn
            self._preset_group.addButton(btn)
            preset_grid.addWidget(btn, idx // cols, idx % cols)
        self._card_layout.addLayout(preset_grid)

        # 10-band vertical sliders grid with left dB scale
        bands_grid = QGridLayout()
        bands_grid.setContentsMargins(0, 4, 0, 2)
        bands_grid.setHorizontalSpacing(8)
        bands_grid.setVerticalSpacing(3)

        scale_col = QVBoxLayout()
        scale_col.setContentsMargins(0, 2, 2, 2)
        for txt in ("+12", "0 dB", "-12"):
            sl = QLabel(txt)
            sl.setObjectName("tinyMuted")
            sl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            scale_col.addWidget(sl)
            if txt != "-12":
                scale_col.addStretch(1)
        scale_wrap = QWidget()
        scale_wrap.setStyleSheet("background: transparent;")
        scale_wrap.setLayout(scale_col)
        scale_wrap.setFixedHeight(132)
        bands_grid.addWidget(scale_wrap, 1, 0)

        for idx, (freq, label_text) in enumerate(zip(EQ_BAND_FREQUENCIES, EQ_BAND_LABELS)):
            col = idx + 1
            gain_lbl = QLabel("0")
            gain_lbl.setObjectName("tinyMuted")
            gain_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            gain_lbl.setFixedWidth(28)

            slider = EqualizerBandSlider(EQ_GAIN_MIN, EQ_GAIN_MAX)
            slider.setToolTip(f"{freq} Hz (double-click to reset to 0 dB)")
            slider.valueChanged.connect(lambda _val, i=idx: self._on_band_changed(i))

            freq_lbl = QLabel(label_text)
            freq_lbl.setObjectName("tinyMuted")
            freq_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)

            self._gain_labels.append(gain_lbl)
            self._sliders.append(slider)
            bands_grid.addWidget(gain_lbl, 0, col, Qt.AlignmentFlag.AlignHCenter)
            bands_grid.addWidget(slider, 1, col, Qt.AlignmentFlag.AlignHCenter)
            bands_grid.addWidget(freq_lbl, 2, col, Qt.AlignmentFlag.AlignHCenter)

        self._card_layout.addLayout(bands_grid)

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet("color: #2A2F38; background-color: #2A2F38; max-height: 1px;")
        self._card_layout.addWidget(sep)

        norm_row = QHBoxLayout()
        norm_row.setContentsMargins(0, 0, 0, 0)
        norm_row.setSpacing(8)
        norm_info = QLabel("Dialogue / Loudness Normalization (dynaudnorm)")
        norm_info.setObjectName("mutedLabel")
        self.normalize_btn = QPushButton("Normalize Audio")
        self.normalize_btn.setObjectName("segmentBtn")
        self.normalize_btn.setCheckable(True)
        self.normalize_btn.setChecked(self._normalize_enabled)
        self.normalize_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.normalize_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.normalize_btn.setToolTip(
            "One-click dialogue boost & loudness leveling via @velo_norm:lavfi=[dynaudnorm=f=150:g=15]\n"
            "Coexists with @velo_eq, audio delay, and 200% volume boost."
        )
        self.normalize_btn.toggled.connect(self._on_normalize_toggled)
        norm_row.addWidget(norm_info, 1)
        norm_row.addWidget(self.normalize_btn)
        self._card_layout.addLayout(norm_row)

        footer = QHBoxLayout()
        footer.setContentsMargins(0, 0, 0, 0)
        footer.setSpacing(8)
        hint = QLabel("Live @velo_eq + @velo_norm · preserves delay & boost")
        hint.setObjectName("tinyMuted")

        self.reset_btn = QPushButton("Reset")
        self.reset_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.reset_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.reset_btn.clicked.connect(lambda: self._on_preset_clicked("Flat"))

        footer.addWidget(hint, 1)
        footer.addWidget(self.reset_btn)
        self._card_layout.addLayout(footer)

        self.set_equalizer(initial or AudioEqualizer(), emit_signal=False)
        self.set_normalize(self._normalize_enabled, emit_signal=False)

    def set_normalize(self, enabled: bool, *, emit_signal: bool = False) -> None:
        want = bool(enabled)
        self._normalize_enabled = want
        self.normalize_btn.blockSignals(True)
        self.normalize_btn.setChecked(want)
        self.normalize_btn.setText("Normalize: On" if want else "Normalize Audio")
        self.normalize_btn.blockSignals(False)
        if emit_signal:
            self.normalize_toggled.emit(want)

    def _on_normalize_toggled(self, checked: bool) -> None:
        want = bool(checked)
        self._normalize_enabled = want
        self.normalize_btn.setText("Normalize: On" if want else "Normalize Audio")
        self.normalize_toggled.emit(want)

    def current_equalizer(self) -> AudioEqualizer:
        return AudioEqualizer(
            gains=tuple(s.value() for s in self._sliders),
            enabled=self._enabled,
        ).normalized()

    def set_equalizer(self, eq: AudioEqualizer, *, emit_signal: bool = False) -> None:
        norm = eq.normalized()
        self._updating = True
        try:
            self._enabled = norm.enabled
            for idx, gain in enumerate(norm.gains):
                self._sliders[idx].setValue(gain)
                self._update_gain_label(idx, gain)
            self._sync_preset_state(norm)
        finally:
            self._updating = False
        if emit_signal:
            self.equalizer_changed.emit(norm)

    def _update_gain_label(self, idx: int, gain: int) -> None:
        lbl = self._gain_labels[idx]
        lbl.setText(f"{gain:+d}" if gain != 0 else "0")
        if not self._enabled:
            lbl.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 10px; background: transparent;")
        elif gain >= 6:
            lbl.setStyleSheet(f"color: {WARNING_AMBER}; font-size: 10px; font-weight: 600; background: transparent;")
        elif gain != 0:
            lbl.setStyleSheet("color: #64B5F6; font-size: 10px; font-weight: 600; background: transparent;")
        else:
            lbl.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 10px; background: transparent;")

    def _sync_preset_state(self, eq: AudioEqualizer) -> None:
        preset = eq.preset_name
        self.enable_btn.setChecked(eq.enabled)
        self.enable_btn.setText("On" if eq.enabled else "Off")
        self.preset_badge.setText(f"{preset} (Off)" if not eq.enabled else preset)
        for name, btn in self._preset_buttons.items():
            btn.setChecked(eq.enabled and name == preset)
        self.reset_btn.setEnabled(not eq.is_flat or not eq.enabled)

    def _on_enable_toggled(self, checked: bool) -> None:
        if self._updating:
            return
        self._enabled = bool(checked)
        for idx in range(len(self._sliders)):
            self._update_gain_label(idx, self._sliders[idx].value())
        eq = self.current_equalizer()
        self._sync_preset_state(eq)
        self.equalizer_changed.emit(eq)

    def _on_band_changed(self, idx: int) -> None:
        if self._updating:
            return
        # Adjusting a band while bypassed automatically re-enables EQ for immediate feedback.
        if not self._enabled:
            self._enabled = True
            for i in range(len(self._sliders)):
                self._update_gain_label(i, self._sliders[i].value())
        else:
            self._update_gain_label(idx, self._sliders[idx].value())
        eq = self.current_equalizer()
        self._sync_preset_state(eq)
        self.equalizer_changed.emit(eq)

    def _on_preset_clicked(self, preset_name: str) -> None:
        self.set_equalizer(AudioEqualizer.from_preset(preset_name, enabled=True), emit_signal=True)


class SleepTimerPopup(OverlayPopup):
    """Floating Sleep Timer popup supporting presets, custom minutes, or end of episode."""

    timer_duration_selected = Signal(int, str)  # minutes, action ('pause' | 'close')
    timer_end_of_episode_selected = Signal(str)  # action ('pause' | 'close')
    timer_action_changed = Signal(str)  # action ('pause' | 'close')
    timer_cancelled = Signal()

    PRESET_MINUTES: tuple[int, ...] = (15, 30, 45, 60)

    def __init__(self, owner_window: QWidget) -> None:
        super().__init__(owner_window, "Sleep Timer")
        self.setMinimumWidth(332)
        self._action = "pause"

        # Status / live countdown banner
        self.status_badge = QLabel("Off")
        self.status_badge.setObjectName("badgeRes")
        self.header_layout.insertWidget(1, self.status_badge)

        self.status_label = QLabel("No sleep timer active.")
        self.status_label.setObjectName("mutedLabel")
        self.status_label.setWordWrap(True)
        self._card_layout.addWidget(self.status_label)

        # Action selector (Pause vs Close app)
        action_hdr = QLabel("When timer ends:")
        action_hdr.setObjectName("tinyMuted")
        self._card_layout.addWidget(action_hdr)

        action_row = QHBoxLayout()
        action_row.setContentsMargins(0, 0, 0, 0)
        action_row.setSpacing(6)
        self._action_group = QButtonGroup(self)
        self._action_group.setExclusive(True)

        self.pause_action_btn = QPushButton("Pause playback")
        self.pause_action_btn.setObjectName("segmentBtn")
        self.pause_action_btn.setCheckable(True)
        self.pause_action_btn.setChecked(True)
        self.pause_action_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.pause_action_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.pause_action_btn.clicked.connect(lambda: self._select_action("pause"))

        self.close_action_btn = QPushButton("Close app")
        self.close_action_btn.setObjectName("segmentBtn")
        self.close_action_btn.setCheckable(True)
        self.close_action_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.close_action_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_action_btn.clicked.connect(lambda: self._select_action("close"))

        self._action_group.addButton(self.pause_action_btn)
        self._action_group.addButton(self.close_action_btn)
        action_row.addWidget(self.pause_action_btn, 1)
        action_row.addWidget(self.close_action_btn, 1)
        self._card_layout.addLayout(action_row)

        # Preset duration pills
        presets_hdr = QLabel("Quick timers:")
        presets_hdr.setObjectName("tinyMuted")
        self._card_layout.addWidget(presets_hdr)

        preset_row = QHBoxLayout()
        preset_row.setContentsMargins(0, 0, 0, 0)
        preset_row.setSpacing(6)
        self.preset_buttons: dict[int, QPushButton] = {}
        for mins in self.PRESET_MINUTES:
            btn = QPushButton(f"{mins}m")
            btn.setObjectName("segmentBtn")
            btn.setCheckable(True)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c, m=mins: self._on_preset_minutes(m))
            self.preset_buttons[mins] = btn
            preset_row.addWidget(btn, 1)
        self._card_layout.addLayout(preset_row)

        # Custom minutes row
        custom_row = QHBoxLayout()
        custom_row.setContentsMargins(0, 0, 0, 0)
        custom_row.setSpacing(8)
        custom_lbl = QLabel("Custom:")
        custom_lbl.setObjectName("mutedLabel")
        self.custom_dec_btn = QPushButton("−")
        self.custom_dec_btn.setFixedSize(28, 28)
        self.custom_dec_btn.setStyleSheet("padding: 0px; font-size: 15px; font-weight: 600;")
        self.custom_dec_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.custom_dec_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.custom_dec_btn.clicked.connect(lambda: self.custom_spin.setValue(max(1, self.custom_spin.value() - 5)))

        self.custom_spin = QSpinBox()
        self.custom_spin.setRange(1, 720)
        self.custom_spin.setValue(20)
        self.custom_spin.setSuffix(" min")
        self.custom_spin.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.custom_spin.setMinimumWidth(84)
        self.custom_spin.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)

        self.custom_inc_btn = QPushButton("+")
        self.custom_inc_btn.setFixedSize(28, 28)
        self.custom_inc_btn.setStyleSheet("padding: 0px; font-size: 15px; font-weight: 600;")
        self.custom_inc_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.custom_inc_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.custom_inc_btn.clicked.connect(lambda: self.custom_spin.setValue(min(720, self.custom_spin.value() + 5)))

        self.custom_start_btn = QPushButton("Start")
        self.custom_start_btn.setObjectName("primaryBtn")
        self.custom_start_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.custom_start_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.custom_start_btn.clicked.connect(self._on_custom_start)
        custom_row.addWidget(custom_lbl)
        custom_row.addWidget(self.custom_dec_btn)
        custom_row.addWidget(self.custom_spin, 1)
        custom_row.addWidget(self.custom_inc_btn)
        custom_row.addWidget(self.custom_start_btn)
        self._card_layout.addLayout(custom_row)

        # End of current episode option
        self.episode_btn = QPushButton("End of current episode")
        self.episode_btn.setObjectName("segmentBtn")
        self.episode_btn.setCheckable(True)
        self.episode_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.episode_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.episode_btn.clicked.connect(self._on_end_of_episode)
        self._card_layout.addWidget(self.episode_btn)

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet("color: #2A2F38; background-color: #2A2F38; max-height: 1px;")
        self._card_layout.addWidget(sep)

        footer = QHBoxLayout()
        footer.setContentsMargins(0, 0, 0, 0)
        footer.addStretch(1)
        self.cancel_btn = QPushButton("Cancel Timer")
        self.cancel_btn.setObjectName("dangerBtn")
        self.cancel_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self.timer_cancelled.emit)
        footer.addWidget(self.cancel_btn)
        self._card_layout.addLayout(footer)

    @property
    def selected_action(self) -> str:
        return self._action

    def _select_action(self, action: str) -> None:
        self._action = "close" if action == "close" else "pause"
        self.pause_action_btn.setChecked(self._action == "pause")
        self.close_action_btn.setChecked(self._action == "close")
        self.timer_action_changed.emit(self._action)

    def _on_preset_minutes(self, minutes: int) -> None:
        self.timer_duration_selected.emit(int(minutes), self._action)

    def _on_custom_start(self) -> None:
        self.timer_duration_selected.emit(int(self.custom_spin.value()), self._action)

    def _on_end_of_episode(self) -> None:
        self.timer_end_of_episode_selected.emit(self._action)

    def update_state(
        self,
        *,
        active: bool,
        badge_text: str,
        status_text: str,
        action: str = "pause",
        active_minutes: int | None = None,
        end_of_episode: bool = False,
    ) -> None:
        self._action = "close" if action == "close" else "pause"
        self.pause_action_btn.setChecked(self._action == "pause")
        self.close_action_btn.setChecked(self._action == "close")
        self.status_badge.setText(badge_text)
        self.status_label.setText(status_text)
        if active:
            self.status_label.setStyleSheet(
                f"color: {WARNING_AMBER}; font-size: 12px; font-weight: 600; background: transparent;"
            )
        else:
            self.status_label.setStyleSheet("color: #9AA4B2; font-size: 12px; background: transparent;")
        for mins, btn in self.preset_buttons.items():
            btn.setChecked(active and not end_of_episode and active_minutes == mins)
        self.episode_btn.setChecked(active and end_of_episode)
        self.cancel_btn.setEnabled(active)
