"""VeloPlay + Windows 11 dark slate & accent blue QSS theme."""

BG_DARK = "#121418"
BG_ELEVATED = "#1C2026"
BG_HOVER = "#242A33"
BG_INPUT = "#16191E"
BORDER_COLOR = "#2A2F38"
ACCENT_BLUE = "#0078D4"
ACCENT_BLUE_LIGHT = "#1E88E5"
ACCENT_BLUE_HOVER = "#2196F3"
TEXT_PRIMARY = "#F0F4F8"
TEXT_SECONDARY = "#9AA4B2"
TEXT_MUTED = "#6B7686"
SUCCESS_GREEN = "#2ECC71"
WARNING_AMBER = "#F5A623"
DANGER_RED = "#E5484D"

APP_QSS = f"""
/* Base */
QWidget {{
    background-color: {BG_DARK};
    color: {TEXT_PRIMARY};
    font-family: "Segoe UI Variable", "Segoe UI", system-ui, sans-serif;
    font-size: 13px;
}}

QMainWindow, QDialog {{
    background-color: {BG_DARK};
}}

/* Scroll Areas */
QScrollArea {{
    background-color: {BG_DARK};
    border: none;
}}

QScrollArea > QWidget > QWidget {{
    background-color: {BG_DARK};
}}

/* Elevated Cards */
QFrame#card, QFrame#dropZone {{
    background-color: {BG_ELEVATED};
    border: 1px solid {BORDER_COLOR};
    border-radius: 8px;
}}

QFrame#card QLabel, QFrame#card QCheckBox, QFrame#card QSlider {{
    background-color: transparent;
}}

QFrame#dropZone:hover {{
    border: 1px solid {ACCENT_BLUE_LIGHT};
    background-color: #1F242C;
}}

QFrame#topHeader {{
    background-color: {BG_ELEVATED};
    border-bottom: 1px solid {BORDER_COLOR};
}}

/* Media Library Cards (Folder / Video / Continue Watching) */
QFrame#mediaCard {{
    background-color: {BG_ELEVATED};
    border: 1px solid {BORDER_COLOR};
    border-radius: 8px;
}}

QFrame#mediaCard:hover {{
    background-color: {BG_HOVER};
    border: 1px solid #3D4757;
}}

QFrame#mediaCard[highlighted="true"] {{
    background-color: #1B2532;
    border: 2px solid {ACCENT_BLUE_LIGHT};
    border-radius: 8px;
}}

QFrame#mediaCard[highlighted="true"]:hover {{
    background-color: #212E3E;
    border: 2px solid {ACCENT_BLUE_HOVER};
}}

QFrame#mediaCard[watched="true"] {{
    background-color: #171A20;
    border: 1px solid #232730;
}}

QFrame#mediaCard[watched="true"]:hover {{
    background-color: #1E222A;
    border: 1px solid #333A46;
}}

QFrame#mediaCard[pinned="true"] {{
    background-color: #1D2129;
    border: 1px solid rgba(245, 166, 35, 0.55);
    border-radius: 8px;
}}

QFrame#mediaCard[pinned="true"]:hover {{
    background-color: #252A34;
    border: 1px solid rgba(245, 166, 35, 0.85);
}}

QFrame#mediaCard[hiddenItem="true"] {{
    background-color: #15171C;
    border: 1px dashed #3A414E;
}}

QFrame#mediaCard[selected="true"] {{
    background-color: #172A40;
    border: 2px solid {ACCENT_BLUE_HOVER};
    border-radius: 8px;
}}

QFrame#mediaCard[selected="true"]:hover {{
    background-color: #1E3550;
    border: 2px solid #42A5F5;
}}

/* Docked Batch Action Bar */
QFrame#batchActionBar {{
    background-color: #182330;
    border-bottom: 1px solid #2D4561;
}}

QFrame#batchActionBar QLabel {{
    background-color: transparent;
}}

QLabel#batchCountBadge {{
    background-color: {ACCENT_BLUE};
    color: #FFFFFF;
    border-radius: 10px;
    padding: 3px 10px;
    font-size: 12px;
    font-weight: 700;
}}

QPushButton#batchBtn {{
    background-color: #1F2D3D;
    color: {TEXT_PRIMARY};
    border: 1px solid #35506E;
    border-radius: 6px;
    padding: 4px 10px;
    font-size: 12px;
    font-weight: 600;
}}

QPushButton#batchBtn:hover {{
    background-color: #293D52;
    border-color: {ACCENT_BLUE_LIGHT};
}}

QPushButton#batchDangerBtn {{
    background-color: rgba(229, 72, 77, 0.20);
    color: #FF8A8D;
    border: 1px solid rgba(229, 72, 77, 0.60);
    border-radius: 6px;
    padding: 4px 10px;
    font-size: 12px;
    font-weight: 600;
}}

QPushButton#batchDangerBtn:hover {{
    background-color: rgba(229, 72, 77, 0.36);
    color: #FFFFFF;
}}

/* Floating Player Overlay Bars */
QFrame#overlayBar {{
    background-color: rgba(18, 20, 24, 218);
    border: 1px solid rgba(42, 47, 56, 220);
    border-radius: 8px;
}}

QFrame#overlayBar QLabel {{
    background-color: transparent;
}}

/* Floating Adjustment / EQ Popups */
QFrame#popupCard {{
    background-color: rgba(22, 26, 32, 246);
    border: 1px solid #384152;
    border-radius: 10px;
}}

QFrame#popupCard QLabel {{
    background-color: transparent;
}}

QLabel#popupHeaderTitle {{
    font-size: 13px;
    font-weight: 700;
    color: {TEXT_PRIMARY};
    background: transparent;
}}

QPushButton#popupCloseBtn {{
    background-color: transparent;
    color: {TEXT_SECONDARY};
    border: 1px solid transparent;
    border-radius: 5px;
    font-size: 16px;
    font-weight: 600;
    padding: 0px;
}}

QPushButton#popupCloseBtn:hover {{
    background-color: rgba(255, 255, 255, 0.10);
    color: {TEXT_PRIMARY};
}}

/* Seekbar Hover Thumbnail Preview Popup */
QFrame#thumbPreviewCard {{
    background-color: rgba(15, 18, 23, 244);
    border: 1px solid #384152;
    border-radius: 8px;
}}

QLabel#thumbPreviewImage {{
    background-color: #0B0D11;
    border: 1px solid #252B36;
    border-radius: 5px;
    color: {TEXT_MUTED};
    font-size: 11px;
}}

QLabel#thumbPreviewTime {{
    color: {TEXT_PRIMARY};
    font-family: "Cascadia Mono", "Consolas", monospace;
    font-size: 11px;
    font-weight: 600;
    background: transparent;
}}

/* Inputs */
QLineEdit {{
    background-color: {BG_INPUT};
    color: {TEXT_PRIMARY};
    border: 1px solid {BORDER_COLOR};
    border-radius: 6px;
    padding: 6px 10px;
    selection-background-color: {ACCENT_BLUE};
}}

QLineEdit:focus {{
    border: 1px solid {ACCENT_BLUE_LIGHT};
    background-color: #191D24;
}}

QSpinBox {{
    background-color: {BG_INPUT};
    color: {TEXT_PRIMARY};
    border: 1px solid {BORDER_COLOR};
    border-radius: 6px;
    padding: 4px 8px;
}}

QSpinBox:focus {{
    border: 1px solid {ACCENT_BLUE_LIGHT};
}}

/* Lists */
QListWidget {{
    background-color: {BG_INPUT};
    color: {TEXT_PRIMARY};
    border: 1px solid {BORDER_COLOR};
    border-radius: 8px;
    padding: 4px;
    outline: none;
}}

QListWidget::item {{
    padding: 8px 10px;
    border-radius: 6px;
}}

QListWidget::item:selected {{
    background-color: rgba(0, 120, 212, 0.35);
    color: #FFFFFF;
}}

QListWidget::item:hover {{
    background-color: {BG_HOVER};
}}

/* Context Menus */
QMenu {{
    background-color: {BG_ELEVATED};
    color: {TEXT_PRIMARY};
    border: 1px solid {BORDER_COLOR};
    border-radius: 8px;
    padding: 6px;
}}

QMenu::item {{
    padding: 7px 18px 7px 12px;
    border-radius: 5px;
}}

QMenu::item:selected {{
    background-color: {ACCENT_BLUE};
    color: #FFFFFF;
}}

QMenu::item:disabled {{
    color: {TEXT_MUTED};
}}

QMenu::separator {{
    height: 1px;
    background: {BORDER_COLOR};
    margin: 5px 6px;
}}

/* Typography */
QLabel#appTitle {{
    font-size: 16px;
    font-weight: 700;
    color: {TEXT_PRIMARY};
    background: transparent;
}}

QLabel#sectionTitle {{
    font-size: 15px;
    font-weight: 600;
    color: {TEXT_PRIMARY};
    background: transparent;
}}

QLabel#cardTitle {{
    font-size: 13px;
    font-weight: 600;
    color: {TEXT_PRIMARY};
    background: transparent;
}}

QLabel#cardTitleDim {{
    font-size: 13px;
    font-weight: 500;
    color: {TEXT_MUTED};
    background: transparent;
}}

QLabel#heroTitle {{
    font-size: 22px;
    font-weight: 600;
    color: {TEXT_PRIMARY};
    background: transparent;
}}

QLabel#mutedLabel {{
    color: {TEXT_SECONDARY};
    font-size: 12px;
    background: transparent;
}}

QLabel#tinyMuted {{
    color: {TEXT_MUTED};
    font-size: 11px;
    background: transparent;
}}

QLabel#videoTitle {{
    font-size: 14px;
    font-weight: 600;
    color: {TEXT_PRIMARY};
    background: transparent;
}}

QLabel#timeLabel {{
    color: {TEXT_SECONDARY};
    font-family: "Cascadia Mono", "Consolas", monospace;
    font-size: 12px;
    background: transparent;
}}

QLabel#badgeBlue {{
    background-color: rgba(0, 120, 212, 0.22);
    color: #64B5F6;
    border: 1px solid {ACCENT_BLUE};
    border-radius: 4px;
    padding: 1px 6px;
    font-size: 10px;
    font-weight: 700;
}}

QLabel#badgeNew {{
    background-color: {ACCENT_BLUE};
    color: #FFFFFF;
    border: none;
    border-radius: 4px;
    padding: 1px 6px;
    font-size: 10px;
    font-weight: 700;
}}

QLabel#badgeRes {{
    background-color: rgba(255, 255, 255, 0.08);
    color: {TEXT_SECONDARY};
    border: 1px solid {BORDER_COLOR};
    border-radius: 4px;
    padding: 1px 5px;
    font-size: 10px;
    font-weight: 600;
}}

QLabel#badgeMeta {{
    background-color: rgba(30, 136, 229, 0.12);
    color: #90CAF9;
    border: 1px solid rgba(30, 136, 229, 0.30);
    border-radius: 4px;
    padding: 1px 5px;
    font-size: 10px;
    font-weight: 600;
}}

QLabel#badgeWatched {{
    background-color: rgba(46, 204, 113, 0.16);
    color: {SUCCESS_GREEN};
    border: 1px solid rgba(46, 204, 113, 0.55);
    border-radius: 4px;
    padding: 1px 6px;
    font-size: 10px;
    font-weight: 700;
}}

QLabel#badgeHidden {{
    background-color: rgba(245, 166, 35, 0.16);
    color: {WARNING_AMBER};
    border: 1px solid rgba(245, 166, 35, 0.45);
    border-radius: 4px;
    padding: 1px 6px;
    font-size: 10px;
    font-weight: 700;
}}

QLabel#badgePinned {{
    background-color: rgba(245, 166, 35, 0.20);
    color: #FFD27D;
    border: 1px solid rgba(245, 166, 35, 0.60);
    border-radius: 4px;
    padding: 1px 6px;
    font-size: 10px;
    font-weight: 700;
}}

QLabel#statValue {{
    font-size: 24px;
    font-weight: 700;
    color: {TEXT_PRIMARY};
    background: transparent;
}}

QPushButton#headerBtn {{
    background-color: {BG_ELEVATED};
    color: {TEXT_PRIMARY};
    border: 1px solid {BORDER_COLOR};
    border-radius: 6px;
    padding: 5px 6px;
    font-size: 12px;
    font-weight: 500;
}}

QPushButton#headerBtn:hover {{
    background-color: {BG_HOVER};
    border-color: #3A414E;
}}

QPushButton#headerBtn:checked {{
    background-color: rgba(0, 120, 212, 0.25);
    border-color: {ACCENT_BLUE_LIGHT};
    color: #FFFFFF;
}}

QLabel#scanBadge {{
    background-color: rgba(30, 136, 229, 0.18);
    color: #64B5F6;
    border: 1px solid rgba(30, 136, 229, 0.45);
    border-radius: 10px;
    padding: 2px 10px;
    font-size: 11px;
    font-weight: 600;
}}

/* Progress Bars (thin card bar) */
QProgressBar#cardProgress {{
    background-color: rgba(255, 255, 255, 0.10);
    border: none;
    border-radius: 2px;
    max-height: 4px;
    min-height: 4px;
}}

QProgressBar#cardProgress::chunk {{
    background-color: {ACCENT_BLUE_LIGHT};
    border-radius: 2px;
}}

/* Buttons */
QPushButton {{
    background-color: {BG_ELEVATED};
    color: {TEXT_PRIMARY};
    border: 1px solid {BORDER_COLOR};
    border-radius: 6px;
    padding: 6px 12px;
    font-weight: 500;
}}

QPushButton:hover {{
    background-color: {BG_HOVER};
    border-color: #3A414E;
}}

QPushButton:pressed {{
    background-color: #16191F;
}}

QPushButton:checked {{
    background-color: rgba(0, 120, 212, 0.25);
    border-color: {ACCENT_BLUE_LIGHT};
    color: #FFFFFF;
}}

QPushButton:disabled {{
    color: {TEXT_MUTED};
    border-color: #22262E;
}}

QPushButton#primaryBtn {{
    background-color: {ACCENT_BLUE};
    border: 1px solid {ACCENT_BLUE_LIGHT};
    color: #FFFFFF;
    font-weight: 600;
    padding: 6px 16px;
    border-radius: 6px;
}}

QPushButton#primaryBtn:hover {{
    background-color: {ACCENT_BLUE_LIGHT};
}}

QPushButton#primaryBtn:pressed {{
    background-color: #0066B8;
}}

QPushButton#resumeBtn {{
    background-color: {ACCENT_BLUE};
    border: 1px solid {ACCENT_BLUE_LIGHT};
    color: #FFFFFF;
    font-size: 11px;
    font-weight: 600;
    padding: 3px 10px;
    border-radius: 5px;
}}

QPushButton#resumeBtn:hover {{
    background-color: {ACCENT_BLUE_HOVER};
}}

QPushButton#dangerBtn {{
    background-color: rgba(229, 72, 77, 0.16);
    border: 1px solid rgba(229, 72, 77, 0.55);
    color: #FF8A8D;
    font-weight: 600;
    padding: 6px 12px;
    border-radius: 6px;
}}

QPushButton#dangerBtn:hover {{
    background-color: rgba(229, 72, 77, 0.30);
    color: #FFFFFF;
}}

QPushButton#segmentBtn {{
    background-color: {BG_INPUT};
    color: {TEXT_SECONDARY};
    border: 1px solid {BORDER_COLOR};
    border-radius: 6px;
    padding: 5px 10px;
    font-size: 12px;
    font-weight: 600;
}}

QPushButton#segmentBtn:hover {{
    background-color: {BG_HOVER};
    color: {TEXT_PRIMARY};
}}

QPushButton#segmentBtn:checked {{
    background-color: {ACCENT_BLUE};
    border-color: {ACCENT_BLUE_LIGHT};
    color: #FFFFFF;
}}

QPushButton#overlayBtn {{
    background-color: rgba(28, 32, 38, 175);
    color: {TEXT_PRIMARY};
    border: 1px solid rgba(42, 47, 56, 200);
    border-radius: 6px;
    padding: 4px 7px;
    font-size: 12px;
    font-weight: 600;
}}

QPushButton#overlayBtn:hover {{
    background-color: rgba(30, 136, 229, 0.30);
    border-color: {ACCENT_BLUE_LIGHT};
}}

QPushButton#overlayBtn:checked, QPushButton#overlayBtn[activeState="true"] {{
    background-color: rgba(0, 120, 212, 0.85);
    border-color: {ACCENT_BLUE_LIGHT};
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
    background-color: rgba(28, 32, 38, 160);
    color: {TEXT_PRIMARY};
    border: 1px solid rgba(42, 47, 56, 180);
    border-radius: 6px;
    padding: 0px;
    min-width: 28px;
}}

QPushButton#overlayIconBtn:hover {{
    background-color: rgba(30, 136, 229, 0.30);
    border-color: {ACCENT_BLUE_LIGHT};
}}

QPushButton#overlayIconBtn:checked, QPushButton#overlayIconBtn[activeState="true"] {{
    background-color: rgba(0, 120, 212, 0.85);
    border-color: {ACCENT_BLUE_LIGHT};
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
    background: transparent;
}}

QPushButton#playBtn {{
    background-color: {ACCENT_BLUE};
    color: #FFFFFF;
    border: 1px solid {ACCENT_BLUE_LIGHT};
    border-radius: 18px;
    min-width: 36px;
    max-width: 36px;
    min-height: 36px;
    max-height: 36px;
    font-size: 14px;
    font-weight: 700;
    padding: 0px;
}}

QPushButton#playBtn:hover {{
    background-color: {ACCENT_BLUE_LIGHT};
}}

QPushButton#iconBtn {{
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 6px;
    padding: 4px 8px;
    color: {TEXT_PRIMARY};
    font-size: 13px;
    font-weight: 600;
}}

QPushButton#iconBtn:hover {{
    background-color: rgba(255, 255, 255, 0.08);
    border-color: rgba(255, 255, 255, 0.12);
}}

/* Sliders */
QSlider::groove:horizontal {{
    border: none;
    height: 4px;
    background: rgba(255, 255, 255, 0.22);
    border-radius: 2px;
}}

QSlider::sub-page:horizontal {{
    background: {ACCENT_BLUE_LIGHT};
    border-radius: 2px;
}}

QSlider::handle:horizontal {{
    background: #FFFFFF;
    border: 2px solid {ACCENT_BLUE};
    width: 12px;
    height: 12px;
    margin: -5px 0;
    border-radius: 7px;
}}

QSlider::handle:horizontal:hover {{
    background: {ACCENT_BLUE_LIGHT};
    border-color: #FFFFFF;
    width: 14px;
    height: 14px;
    margin: -6px 0;
    border-radius: 8px;
}}

/* ComboBox */
QComboBox {{
    background-color: {BG_INPUT};
    color: {TEXT_PRIMARY};
    border: 1px solid {BORDER_COLOR};
    border-radius: 6px;
    padding: 5px 10px;
    min-width: 90px;
    font-size: 12px;
}}

QComboBox:hover {{
    border-color: {ACCENT_BLUE_LIGHT};
}}

QComboBox::drop-down {{
    border: none;
    width: 18px;
}}

QComboBox QAbstractItemView {{
    background-color: {BG_ELEVATED};
    color: {TEXT_PRIMARY};
    border: 1px solid {BORDER_COLOR};
    selection-background-color: {ACCENT_BLUE};
    selection-color: #FFFFFF;
    outline: none;
}}

/* ToolTip */
QToolTip {{
    background-color: {BG_ELEVATED};
    color: {TEXT_PRIMARY};
    border: 1px solid {BORDER_COLOR};
    border-radius: 4px;
    padding: 4px 8px;
    font-size: 12px;
}}

/* Status Bar */
QStatusBar {{
    background-color: {BG_ELEVATED};
    color: {TEXT_SECONDARY};
    border-top: 1px solid {BORDER_COLOR};
    font-size: 12px;
}}

/* ScrollBars */
QScrollBar:vertical {{
    background: transparent;
    width: 8px;
    margin: 2px 0;
}}

QScrollBar::handle:vertical {{
    background: #303744;
    border-radius: 4px;
    min-height: 28px;
}}

QScrollBar::handle:vertical:hover {{
    background: #424B5C;
}}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0px;
}}

QScrollBar:horizontal {{
    background: transparent;
    height: 8px;
    margin: 0 2px;
}}

QScrollBar::handle:horizontal {{
    background: #303744;
    border-radius: 4px;
    min-width: 28px;
}}

QScrollBar::handle:horizontal:hover {{
    background: #424B5C;
}}

QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
    width: 0px;
}}
"""
