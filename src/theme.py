"""VeloPlay theme & accent preset generator."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

THEME_ID_SETTING_KEY = "theme_id"
ACCENT_ID_SETTING_KEY = "accent_id"

DEFAULT_THEME_ID = "dark_slate"
DEFAULT_ACCENT_ID = "blue"


@dataclass(frozen=True, slots=True)
class BaseTheme:
    id: str
    label: str
    bg_dark: str
    bg_elevated: str
    bg_hover: str
    bg_input: str
    border_color: str
    card_watched: str
    card_watched_border: str
    card_watched_hover: str
    card_pinned: str
    card_hidden: str
    dropzone_hover: str
    overlay_bg: str
    overlay_icon_bg: str


@dataclass(frozen=True, slots=True)
class AccentPreset:
    id: str
    label: str
    primary: str
    light: str
    hover: str
    soft_bg: str
    soft_bg_hover: str


BASE_THEMES: dict[str, BaseTheme] = {
    "dark_slate": BaseTheme(
        id="dark_slate",
        label="Dark Slate",
        bg_dark="#121418",
        bg_elevated="#1C2026",
        bg_hover="#242A33",
        bg_input="#16191E",
        border_color="#2A2F38",
        card_watched="#171A20",
        card_watched_border="#232730",
        card_watched_hover="#1E222A",
        card_pinned="#1D2129",
        card_hidden="#15171C",
        dropzone_hover="#1F242C",
        overlay_bg="rgba(28, 32, 38, 175)",
        overlay_icon_bg="rgba(28, 32, 38, 160)",
    ),
    "amoled": BaseTheme(
        id="amoled",
        label="AMOLED Black",
        bg_dark="#000000",
        bg_elevated="#111318",
        bg_hover="#1A1D24",
        bg_input="#0A0B0E",
        border_color="#23262E",
        card_watched="#0B0C0F",
        card_watched_border="#1B1E25",
        card_watched_hover="#14171D",
        card_pinned="#121419",
        card_hidden="#08090C",
        dropzone_hover="#14171E",
        overlay_bg="rgba(12, 14, 18, 200)",
        overlay_icon_bg="rgba(12, 14, 18, 185)",
    ),
}

ACCENT_PRESETS: dict[str, AccentPreset] = {
    "blue": AccentPreset(
        id="blue",
        label="Velo Blue / Cyan",
        primary="#0078D4",
        light="#00C2FF",
        hover="#2196F3",
        soft_bg="#1B2532",
        soft_bg_hover="#212E3E",
    ),
    "emerald": AccentPreset(
        id="emerald",
        label="Emerald",
        primary="#10B981",
        light="#34D399",
        hover="#059669",
        soft_bg="#122822",
        soft_bg_hover="#17332B",
    ),
    "violet": AccentPreset(
        id="violet",
        label="Violet",
        primary="#8B5CF6",
        light="#A78BFA",
        hover="#7C3AED",
        soft_bg="#211936",
        soft_bg_hover="#2B2145",
    ),
    "amber": AccentPreset(
        id="amber",
        label="Amber",
        primary="#F59E0B",
        light="#FBBF24",
        hover="#D97706",
        soft_bg="#2C2211",
        soft_bg_hover="#382B15",
    ),
}

# Backward-compatible default constants
BG_DARK = BASE_THEMES[DEFAULT_THEME_ID].bg_dark
BG_ELEVATED = BASE_THEMES[DEFAULT_THEME_ID].bg_elevated
BG_HOVER = BASE_THEMES[DEFAULT_THEME_ID].bg_hover
BG_INPUT = BASE_THEMES[DEFAULT_THEME_ID].bg_input
BORDER_COLOR = BASE_THEMES[DEFAULT_THEME_ID].border_color
ACCENT_BLUE = ACCENT_PRESETS[DEFAULT_ACCENT_ID].primary
ACCENT_BLUE_LIGHT = "#1E88E5"
ACCENT_BLUE_HOVER = ACCENT_PRESETS[DEFAULT_ACCENT_ID].hover
TEXT_PRIMARY = "#F0F4F8"
TEXT_SECONDARY = "#9AA4B2"
TEXT_MUTED = "#6B7686"
SUCCESS_GREEN = "#2ECC71"
WARNING_AMBER = "#F5A623"
DANGER_RED = "#E5484D"

_ACTIVE_THEME_ID = DEFAULT_THEME_ID
_ACTIVE_ACCENT_ID = DEFAULT_ACCENT_ID


def normalize_theme_id(theme_id: str | None) -> str:
    key = (theme_id or "").strip().lower()
    return key if key in BASE_THEMES else DEFAULT_THEME_ID


def normalize_accent_id(accent_id: str | None) -> str:
    key = (accent_id or "").strip().lower()
    return key if key in ACCENT_PRESETS else DEFAULT_ACCENT_ID


def get_theme_tokens(
    theme_id: str | None = None,
    accent_id: str | None = None,
) -> dict[str, str]:
    t = BASE_THEMES[normalize_theme_id(theme_id or _ACTIVE_THEME_ID)]
    a = ACCENT_PRESETS[normalize_accent_id(accent_id or _ACTIVE_ACCENT_ID)]
    return {
        "theme_id": t.id,
        "accent_id": a.id,
        "bg_dark": t.bg_dark,
        "bg_elevated": t.bg_elevated,
        "bg_hover": t.bg_hover,
        "bg_input": t.bg_input,
        "border_color": t.border_color,
        "accent": a.primary,
        "accent_light": a.light,
        "accent_hover": a.hover,
        "accent_soft_bg": a.soft_bg,
        "accent_soft_bg_hover": a.soft_bg_hover,
        "text_primary": TEXT_PRIMARY,
        "text_secondary": TEXT_SECONDARY,
        "text_muted": TEXT_MUTED,
        "success": SUCCESS_GREEN,
        "warning": WARNING_AMBER,
        "danger": DANGER_RED,
    }


def _hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.lstrip("#")
    if len(h) == 6:
        return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
    return (0, 120, 212)


def build_app_qss(
    theme_id: str | None = None,
    accent_id: str | None = None,
) -> str:
    """Generate the complete application QSS from base theme + accent tokens."""
    t = BASE_THEMES[normalize_theme_id(theme_id)]
    a = ACCENT_PRESETS[normalize_accent_id(accent_id)]
    ar, ag, ab = _hex_to_rgb(a.primary)
    lr, lg, lb = _hex_to_rgb(a.light)

    return f"""
/* Base */
QWidget {{
    background-color: {t.bg_dark};
    color: {TEXT_PRIMARY};
    font-family: "Segoe UI Variable", "Segoe UI", system-ui, sans-serif;
    font-size: 13px;
}}

QMainWindow, QDialog {{
    background-color: {t.bg_dark};
}}

/* Scroll Areas */
QScrollArea {{
    background-color: {t.bg_dark};
    border: none;
}}

QScrollArea > QWidget > QWidget {{
    background-color: {t.bg_dark};
}}

/* Elevated Cards */
QFrame#card, QFrame#dropZone {{
    background-color: {t.bg_elevated};
    border: 1px solid {t.border_color};
    border-radius: 8px;
}}

QFrame#card QLabel, QFrame#card QCheckBox, QFrame#card QSlider {{
    background-color: transparent;
}}

QFrame#dropZone:hover {{
    border: 1px solid {a.light};
    background-color: {t.dropzone_hover};
}}

QFrame#topHeader {{
    background-color: {t.bg_elevated};
    border-bottom: 1px solid {t.border_color};
}}

/* Media Library Cards (Folder / Video / Continue Watching) */
QFrame#mediaCard {{
    background-color: {t.bg_elevated};
    border: 1px solid {t.border_color};
    border-radius: 8px;
}}

QFrame#mediaCard:hover {{
    background-color: {t.bg_hover};
    border: 1px solid #3D4757;
}}

QFrame#mediaCard[highlighted="true"] {{
    background-color: {a.soft_bg};
    border: 2px solid {a.light};
    border-radius: 8px;
}}

QFrame#mediaCard[highlighted="true"]:hover {{
    background-color: {a.soft_bg_hover};
    border: 2px solid {a.hover};
}}

QFrame#mediaCard[watched="true"] {{
    background-color: {t.card_watched};
    border: 1px solid {t.card_watched_border};
}}

QFrame#mediaCard[watched="true"]:hover {{
    background-color: {t.card_watched_hover};
    border: 1px solid #333A46;
}}

QFrame#mediaCard[pinned="true"] {{
    background-color: {t.card_pinned};
    border: 1px solid rgba(245, 166, 35, 0.55);
    border-radius: 8px;
}}

QFrame#mediaCard[pinned="true"]:hover {{
    background-color: {t.bg_hover};
    border: 1px solid rgba(245, 166, 35, 0.85);
}}

QFrame#mediaCard[hiddenItem="true"] {{
    background-color: {t.card_hidden};
    border: 1px dashed #3A414E;
}}

QFrame#mediaCard[selected="true"] {{
    background-color: {a.soft_bg};
    border: 2px solid {a.light};
    border-radius: 8px;
}}

QFrame#mediaCard[selected="true"]:hover {{
    background-color: {a.soft_bg_hover};
    border: 2px solid {a.hover};
}}

QFrame#batchActionBar {{
    background-color: {t.bg_elevated};
    border-top: 1px solid {a.light};
}}

QFrame#batchActionBar QLabel {{
    background-color: transparent;
}}

QLabel#selectionBadge {{
    background-color: {a.primary};
    color: #FFFFFF;
    border: 1px solid {a.light};
    border-radius: 10px;
    font-size: 11px;
    font-weight: 700;
}}

QLabel#selectionBadgeUnchecked {{
    background-color: rgba(15, 18, 24, 175);
    color: transparent;
    border: 1.5px solid rgba(240, 244, 248, 0.65);
    border-radius: 10px;
}}

QFrame#mediaCard QLabel {{
    background-color: transparent;
}}

QFrame#thumbFrame {{
    background-color: #0D0F13;
    border-radius: 6px;
}}

/* Typography */
QLabel#appTitle {{
    font-size: 19px;
    font-weight: 700;
    color: {TEXT_PRIMARY};
    background-color: transparent;
}}

QLabel#sectionTitle {{
    font-size: 14px;
    font-weight: 600;
    color: {TEXT_PRIMARY};
    background-color: transparent;
}}

QLabel#cardTitle {{
    font-size: 13px;
    font-weight: 600;
    color: {TEXT_PRIMARY};
    background-color: transparent;
}}

QLabel#cardMeta {{
    font-size: 11px;
    color: {TEXT_SECONDARY};
    background-color: transparent;
}}

QLabel#mutedLabel {{
    color: {TEXT_SECONDARY};
    font-size: 12px;
    background-color: transparent;
}}

QLabel#tinyMuted {{
    color: {TEXT_MUTED};
    font-size: 11px;
    background-color: transparent;
}}

QLabel#videoTitle {{
    color: {TEXT_PRIMARY};
    font-size: 13px;
    font-weight: 600;
    background-color: transparent;
}}

QLabel#timeLabel {{
    color: {TEXT_SECONDARY};
    font-family: "Cascadia Mono", "Consolas", monospace;
    font-size: 12px;
    background-color: transparent;
}}

QLabel#remainingTimeLabel {{
    color: {TEXT_MUTED};
    font-family: "Cascadia Mono", "Consolas", monospace;
    font-size: 12px;
    background-color: transparent;
}}

/* Badges */
QLabel#badgeRes {{
    background-color: rgba({ar}, {ag}, {ab}, 0.22);
    color: {a.light};
    border: 1px solid rgba({lr}, {lg}, {lb}, 0.42);
    border-radius: 4px;
    padding: 1px 6px;
    font-size: 10px;
    font-weight: 700;
}}

QLabel#badgeWatched {{
    background-color: rgba(46, 204, 113, 0.20);
    color: #5CE694;
    border: 1px solid rgba(46, 204, 113, 0.45);
    border-radius: 4px;
    padding: 1px 6px;
    font-size: 10px;
    font-weight: 700;
}}

QLabel#badgeWarn {{
    background-color: rgba(245, 166, 35, 0.20);
    color: #F8C05A;
    border: 1px solid rgba(245, 166, 35, 0.45);
    border-radius: 4px;
    padding: 1px 6px;
    font-size: 10px;
    font-weight: 700;
}}

QLabel#badgePinned {{
    background-color: rgba(245, 166, 35, 0.22);
    color: #FFD27D;
    border: 1px solid rgba(245, 166, 35, 0.50);
    border-radius: 4px;
    padding: 1px 6px;
    font-size: 10px;
    font-weight: 700;
}}

QLabel#badgeQueue {{
    background-color: rgba({ar}, {ag}, {ab}, 0.24);
    color: {a.light};
    border: 1px solid rgba({lr}, {lg}, {lb}, 0.50);
    border-radius: 4px;
    padding: 1px 6px;
    font-size: 10px;
    font-weight: 700;
}}

QLabel#badgeHidden {{
    background-color: rgba(154, 164, 178, 0.16);
    color: #B4BECB;
    border: 1px solid rgba(154, 164, 178, 0.35);
    border-radius: 4px;
    padding: 1px 6px;
    font-size: 10px;
    font-weight: 700;
}}

QLabel#badgeMissing {{
    background-color: rgba(229, 72, 77, 0.22);
    color: #FF8A8D;
    border: 1px solid rgba(229, 72, 77, 0.45);
    border-radius: 4px;
    padding: 1px 6px;
    font-size: 10px;
    font-weight: 700;
}}

/* Status Dots */
QLabel#statusDotOk {{
    color: {SUCCESS_GREEN};
    font-size: 11px;
    background-color: transparent;
}}

QLabel#statusDotErr {{
    color: {DANGER_RED};
    font-size: 11px;
    background-color: transparent;
}}

/* Buttons */
QPushButton {{
    background-color: {t.bg_elevated};
    color: {TEXT_PRIMARY};
    border: 1px solid {t.border_color};
    border-radius: 6px;
    padding: 6px 13px;
    font-weight: 500;
}}

QPushButton:hover {{
    background-color: {t.bg_hover};
    border-color: #3A4250;
}}

QPushButton:pressed {{
    background-color: {t.bg_input};
}}

QPushButton:disabled {{
    color: {TEXT_MUTED};
    background-color: {t.card_hidden};
    border-color: {t.card_watched_border};
}}

QPushButton:checked {{
    background-color: {a.soft_bg};
    border-color: {a.light};
    color: #FFFFFF;
}}

QPushButton#headerBtn {{
    background-color: {t.bg_elevated};
    color: {TEXT_PRIMARY};
    border: 1px solid {t.border_color};
    border-radius: 6px;
    padding: 4px 10px;
    font-size: 12px;
    font-weight: 500;
}}

QPushButton#headerBtn:hover {{
    background-color: {t.bg_hover};
    border-color: #3A4250;
}}

QPushButton#headerBtn:checked {{
    background-color: {a.soft_bg};
    border-color: {a.light};
    color: #FFFFFF;
}}

QPushButton#primaryBtn {{
    background-color: {a.primary};
    border: 1px solid {a.light};
    color: #FFFFFF;
    font-weight: 600;
}}

QPushButton#primaryBtn:hover {{
    background-color: {a.hover};
}}

QPushButton#primaryBtn:pressed {{
    background-color: {a.primary};
}}

QPushButton#dangerBtn {{
    background-color: rgba(229, 72, 77, 0.14);
    border: 1px solid rgba(229, 72, 77, 0.45);
    color: #FF8A8D;
}}

QPushButton#dangerBtn:hover {{
    background-color: rgba(229, 72, 77, 0.25);
}}

QPushButton#segmentBtn {{
    background-color: {t.bg_input};
    border: 1px solid {t.border_color};
    border-radius: 6px;
    padding: 4px 10px;
    font-size: 12px;
    color: {TEXT_SECONDARY};
}}

QPushButton#segmentBtn:hover {{
    color: {TEXT_PRIMARY};
    background-color: {t.bg_hover};
}}

QPushButton#segmentBtn:checked {{
    background-color: {a.primary};
    border-color: {a.light};
    color: #FFFFFF;
    font-weight: 600;
}}

QPushButton#playBtn {{
    background-color: {a.primary};
    border: 1px solid {a.light};
    border-radius: 17px;
    color: #FFFFFF;
    min-width: 34px;
    max-width: 34px;
    min-height: 34px;
    max-height: 34px;
    padding: 0px;
}}

QPushButton#playBtn:hover {{
    background-color: {a.hover};
}}

/* Inputs, Combos, SpinBoxes */
QLineEdit, QComboBox, QSpinBox, QKeySequenceEdit {{
    background-color: {t.bg_input};
    color: {TEXT_PRIMARY};
    border: 1px solid {t.border_color};
    border-radius: 6px;
    padding: 5px 10px;
    selection-background-color: {a.primary};
}}

QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QKeySequenceEdit:focus {{
    border: 1px solid {a.light};
}}

QComboBox::drop-down {{
    border: none;
    width: 22px;
}}

QComboBox QAbstractItemView {{
    background-color: {t.bg_elevated};
    color: {TEXT_PRIMARY};
    border: 1px solid {t.border_color};
    selection-background-color: {a.primary};
    outline: none;
}}

QCheckBox {{
    spacing: 8px;
    color: {TEXT_PRIMARY};
}}

QCheckBox::indicator {{
    width: 16px;
    height: 16px;
    border-radius: 4px;
    border: 1px solid {t.border_color};
    background-color: {t.bg_input};
}}

QCheckBox::indicator:hover {{
    border-color: {a.light};
}}

QCheckBox::indicator:checked {{
    background-color: {a.primary};
    border-color: {a.light};
}}

/* Menus */
QMenu {{
    background-color: {t.bg_elevated};
    color: {TEXT_PRIMARY};
    border: 1px solid {t.border_color};
    border-radius: 8px;
    padding: 5px;
}}

QMenu::item {{
    padding: 6px 24px 6px 12px;
    border-radius: 5px;
}}

QMenu::item:selected {{
    background-color: {a.primary};
    color: #FFFFFF;
}}

QMenu::item:disabled {{
    color: {TEXT_MUTED};
}}

QMenu::separator {{
    height: 1px;
    background-color: {t.border_color};
    margin: 4px 8px;
}}

/* Progress Bar */
QProgressBar {{
    background-color: {t.bg_input};
    border: none;
    border-radius: 2px;
}}

QProgressBar::chunk {{
    background-color: {a.light};
    border-radius: 2px;
}}

/* List Widget */
QListWidget {{
    background-color: {t.bg_input};
    border: 1px solid {t.border_color};
    border-radius: 6px;
    padding: 4px;
    outline: none;
}}

QListWidget::item {{
    padding: 7px 10px;
    border-radius: 5px;
}}

QListWidget::item:selected {{
    background-color: {a.primary};
    color: #FFFFFF;
}}

QListWidget::item:hover {{
    background-color: {t.bg_hover};
}}

/* Tab Widget */
QTabWidget::pane {{
    border: 1px solid {t.border_color};
    border-radius: 8px;
    background-color: {t.bg_elevated};
    top: -1px;
}}

QTabBar::tab {{
    background-color: {t.bg_input};
    color: {TEXT_SECONDARY};
    border: 1px solid {t.border_color};
    border-bottom: none;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    padding: 6px 14px;
    margin-right: 4px;
}}

QTabBar::tab:selected {{
    background-color: {t.bg_elevated};
    color: {TEXT_PRIMARY};
    border-color: {a.light};
}}

/* Scrollbars */
QScrollBar:vertical {{
    background-color: transparent;
    width: 8px;
    margin: 2px;
}}

QScrollBar::handle:vertical {{
    background-color: #323946;
    border-radius: 4px;
    min-height: 28px;
}}

QScrollBar::handle:vertical:hover {{
    background-color: #465062;
}}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0px;
}}

QScrollBar:horizontal {{
    background-color: transparent;
    height: 8px;
    margin: 2px;
}}

QScrollBar::handle:horizontal {{
    background-color: #323946;
    border-radius: 4px;
    min-width: 28px;
}}

QScrollBar::handle:horizontal:hover {{
    background-color: #465062;
}}

QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
    width: 0px;
}}

/* Translucent Floating Overlay Bars */
QFrame#overlayBar {{
    background-color: {t.overlay_bg};
    border: 1px solid rgba(255, 255, 255, 0.12);
    border-radius: 10px;
}}

QPushButton#overlayBtn {{
    background-color: {t.overlay_bg};
    color: {TEXT_PRIMARY};
    border: 1px solid rgba(42, 47, 56, 200);
    border-radius: 6px;
    padding: 4px 7px;
    font-size: 12px;
    font-weight: 600;
}}

QPushButton#overlayBtn:hover {{
    background-color: rgba({ar}, {ag}, {ab}, 0.30);
    border-color: {a.light};
}}

QPushButton#overlayBtn:checked, QPushButton#overlayBtn[activeState="true"] {{
    background-color: rgba({ar}, {ag}, {ab}, 0.85);
    border-color: {a.light};
    color: #FFFFFF;
}}

QPushButton#overlayBtn[warnState="true"] {{
    background-color: rgba(245, 166, 35, 0.28);
    border-color: {WARNING_AMBER};
    color: #FFD27D;
}}

QPushButton#overlayBtn:disabled {{
    background-color: rgba(24, 27, 33, 120);
    border-color: rgba(42, 47, 56, 120);
    color: {TEXT_MUTED};
}}

QPushButton#overlayIconBtn {{
    background-color: {t.overlay_icon_bg};
    color: {TEXT_PRIMARY};
    border: 1px solid rgba(42, 47, 56, 180);
    border-radius: 6px;
    padding: 0px;
    min-width: 28px;
}}

QPushButton#overlayIconBtn:hover {{
    background-color: rgba({ar}, {ag}, {ab}, 0.30);
    border-color: {a.light};
}}

QPushButton#overlayIconBtn:checked, QPushButton#overlayIconBtn[activeState="true"] {{
    background-color: rgba({ar}, {ag}, {ab}, 0.85);
    border-color: {a.light};
    color: #FFFFFF;
}}

QPushButton#overlayIconBtn:disabled {{
    color: {TEXT_MUTED};
    background-color: rgba(24, 27, 33, 95);
    border-color: rgba(42, 47, 56, 100);
}}

QLabel#volumeBoostLabel {{
    color: {WARNING_AMBER};
    font-family: "Cascadia Mono", "Consolas", monospace;
    font-size: 12px;
    font-weight: 700;
    background-color: transparent;
}}

/* Floating Preview & Control Popups */
QFrame#previewCard, QFrame#popupCard {{
    background-color: {t.bg_elevated};
    border: 1px solid rgba(255, 255, 255, 0.14);
    border-radius: 10px;
}}

QFrame#previewCard QLabel, QFrame#popupCard QLabel {{
    background-color: transparent;
}}

QLabel#previewPlaceholder {{
    background-color: #0D0F13;
    border: 1px solid {t.border_color};
    border-radius: 6px;
    color: {TEXT_MUTED};
    font-size: 11px;
}}

QLabel#previewTime {{
    color: {TEXT_PRIMARY};
    font-family: "Cascadia Mono", "Consolas", monospace;
    font-size: 12px;
    font-weight: 700;
    background-color: transparent;
}}

QLabel#popupHeaderTitle {{
    color: {TEXT_PRIMARY};
    font-size: 13px;
    font-weight: 700;
    background-color: transparent;
}}

QPushButton#popupCloseBtn {{
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 5px;
    color: {TEXT_SECONDARY};
    font-size: 15px;
    font-weight: 600;
    padding: 0px;
}}

QPushButton#popupCloseBtn:hover {{
    background-color: rgba(229, 72, 77, 0.22);
    border-color: rgba(229, 72, 77, 0.45);
    color: #FF8A8D;
}}

/* Subtle Update & Portable Badges */
QLabel#badgeUpdate {{
    background-color: rgba({ar}, {ag}, {ab}, 0.22);
    color: {a.light};
    border: 1px solid rgba({lr}, {lg}, {lb}, 0.50);
    border-radius: 5px;
    padding: 2px 8px;
    font-size: 11px;
    font-weight: 600;
}}

QLabel#badgePortable {{
    background-color: rgba(16, 185, 129, 0.18);
    color: #34D399;
    border: 1px solid rgba(16, 185, 129, 0.45);
    border-radius: 5px;
    padding: 2px 8px;
    font-size: 11px;
    font-weight: 600;
}}

/* Tooltips */
QToolTip {{
    background-color: {t.bg_elevated};
    color: {TEXT_PRIMARY};
    border: 1px solid {t.border_color};
    border-radius: 5px;
    padding: 4px 8px;
}}

/* Dialog Message Boxes */
QMessageBox {{
    background-color: {t.bg_elevated};
}}
"""


APP_QSS = build_app_qss(DEFAULT_THEME_ID, DEFAULT_ACCENT_ID)


def apply_app_theme(
    app: Any,
    theme_id: str | None = None,
    accent_id: str | None = None,
) -> dict[str, str]:
    """Apply the chosen base theme + accent preset live to the QApplication."""
    global _ACTIVE_THEME_ID, _ACTIVE_ACCENT_ID
    _ACTIVE_THEME_ID = normalize_theme_id(theme_id)
    _ACTIVE_ACCENT_ID = normalize_accent_id(accent_id)
    qss = build_app_qss(_ACTIVE_THEME_ID, _ACTIVE_ACCENT_ID)
    if app is not None:
        app.setStyleSheet(qss)
    return get_theme_tokens(_ACTIVE_THEME_ID, _ACTIVE_ACCENT_ID)


def load_theme_settings(db: Any) -> tuple[str, str]:
    theme_id = normalize_theme_id(db.get_setting(THEME_ID_SETTING_KEY, DEFAULT_THEME_ID))
    accent_id = normalize_accent_id(db.get_setting(ACCENT_ID_SETTING_KEY, DEFAULT_ACCENT_ID))
    return theme_id, accent_id


def save_theme_settings(db: Any, theme_id: str, accent_id: str) -> tuple[str, str]:
    norm_t = normalize_theme_id(theme_id)
    norm_a = normalize_accent_id(accent_id)
    db.set_setting(THEME_ID_SETTING_KEY, norm_t)
    db.set_setting(ACCENT_ID_SETTING_KEY, norm_a)
    return norm_t, norm_a
