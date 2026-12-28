"""Centralized player shortcut presets, custom key remapping, and conflict detection."""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon, QKeySequence
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QKeySequenceEdit,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from src.config import get_app_icon_path
from src.win32_utils import apply_dark_titlebar

SHORTCUT_PRESET_SETTING_KEY = "shortcut_preset"
SHORTCUT_OVERRIDES_SETTING_KEY = "shortcut_overrides"
DEFAULT_SHORTCUT_PRESET = "vlc"


@dataclass(frozen=True, slots=True)
class ShortcutActionSpec:
    id: str
    label: str
    category: str


# Note: NO Skip Intro fixed-second fallback hotkey is included (chapter-only Skip pill uses Tab).
SHORTCUT_ACTIONS: tuple[ShortcutActionSpec, ...] = (
    ShortcutActionSpec("fullscreen", "Toggle Fullscreen", "Playback & Window"),
    ShortcutActionSpec("pip", "Toggle Picture-in-Picture", "Playback & Window"),
    ShortcutActionSpec("screen_lock", "Toggle Screen Lock", "Playback & Window"),
    ShortcutActionSpec("play_pause", "Play / Pause (alt key; Space tap/hold stays active)", "Playback & Window"),
    ShortcutActionSpec("seek_back", "Seek Backward (Short)", "Seeking & Chapters"),
    ShortcutActionSpec("seek_forward", "Seek Forward (Short)", "Seeking & Chapters"),
    ShortcutActionSpec("seek_back_fine", "Seek Backward (Fine)", "Seeking & Chapters"),
    ShortcutActionSpec("seek_forward_fine", "Seek Forward (Fine)", "Seeking & Chapters"),
    ShortcutActionSpec("seek_back_long", "Seek Backward (Long)", "Seeking & Chapters"),
    ShortcutActionSpec("seek_forward_long", "Seek Forward (Long)", "Seeking & Chapters"),
    ShortcutActionSpec("prev_chapter", "Previous Chapter", "Seeking & Chapters"),
    ShortcutActionSpec("next_chapter", "Next Chapter", "Seeking & Chapters"),
    ShortcutActionSpec("prev_video", "Previous Video in Playlist", "Playlist"),
    ShortcutActionSpec("next_video", "Next Video in Playlist", "Playlist"),
    ShortcutActionSpec("volume_up", "Volume Up", "Audio"),
    ShortcutActionSpec("volume_down", "Volume Down", "Audio"),
    ShortcutActionSpec("mute", "Mute / Unmute", "Audio"),
    ShortcutActionSpec("night_mode", "Toggle Picture Night Mode", "Video"),
    ShortcutActionSpec("cycle_aspect", "Cycle Aspect Ratio", "Video"),
    ShortcutActionSpec("cycle_crop", "Cycle Crop Mode", "Video"),
    ShortcutActionSpec("speed_down", "Decrease Speed", "Speed"),
    ShortcutActionSpec("speed_up", "Increase Speed", "Speed"),
    ShortcutActionSpec("speed_reset", "Reset Speed (1.0x)", "Speed"),
    ShortcutActionSpec("cycle_audio", "Cycle Audio Track", "Tracks & Sync"),
    ShortcutActionSpec("cycle_sub", "Cycle Primary Subtitles", "Tracks & Sync"),
    ShortcutActionSpec("cycle_sub_sec", "Cycle Secondary Subtitles", "Tracks & Sync"),
    ShortcutActionSpec("sub_delay_down", "Subtitle Delay -50 ms", "Tracks & Sync"),
    ShortcutActionSpec("sub_delay_up", "Subtitle Delay +50 ms", "Tracks & Sync"),
    ShortcutActionSpec("audio_delay_down", "Audio Delay -50 ms", "Tracks & Sync"),
    ShortcutActionSpec("audio_delay_up", "Audio Delay +50 ms", "Tracks & Sync"),
    ShortcutActionSpec("add_bookmark", "Add Scene Bookmark", "Extras"),
    ShortcutActionSpec("toggle_stats", "Toggle Stats for Nerds HUD", "Extras"),
    ShortcutActionSpec("frame_step", "Next Frame", "Extras"),
    ShortcutActionSpec("cycle_loop", "Cycle Loop Mode", "Extras"),
    ShortcutActionSpec("cycle_ab_loop", "A-B Repeat", "Extras"),
)

PRESET_LABELS: dict[str, str] = {
    "vlc": "VLC (Default)",
    "youtube": "YouTube",
    "mpv": "mpv",
}

SHORTCUT_PRESETS: dict[str, dict[str, str]] = {
    "vlc": {
        "fullscreen": "F",
        "pip": "Alt+P",
        "screen_lock": "",
        "play_pause": "",
        "seek_back": "Left",
        "seek_forward": "Right",
        "seek_back_fine": "Shift+Left",
        "seek_forward_fine": "Shift+Right",
        "seek_back_long": "Ctrl+Left",
        "seek_forward_long": "Ctrl+Right",
        "prev_chapter": "PgUp",
        "next_chapter": "PgDown",
        "prev_video": "P",
        "next_video": "N",
        "volume_up": "Up",
        "volume_down": "Down",
        "mute": "M",
        "night_mode": "",
        "cycle_aspect": "A",
        "cycle_crop": "C",
        "speed_down": "[",
        "speed_up": "]",
        "speed_reset": "=",
        "cycle_audio": "B",
        "cycle_sub": "V",
        "cycle_sub_sec": "Shift+V",
        "sub_delay_down": "G",
        "sub_delay_up": "H",
        "audio_delay_down": "J",
        "audio_delay_up": "K",
        "add_bookmark": "Ctrl+B",
        "toggle_stats": "I",
        "frame_step": "E",
        "cycle_loop": "L",
        "cycle_ab_loop": "Shift+L",
    },
    "youtube": {
        "fullscreen": "F",
        "pip": "Alt+P",
        "screen_lock": "",
        "play_pause": "K",
        "seek_back": "J",
        "seek_forward": "L",
        "seek_back_fine": "Left",
        "seek_forward_fine": "Right",
        "seek_back_long": "Ctrl+Left",
        "seek_forward_long": "Ctrl+Right",
        "prev_chapter": "PgUp",
        "next_chapter": "PgDown",
        "prev_video": "Shift+P",
        "next_video": "Shift+N",
        "volume_up": "Up",
        "volume_down": "Down",
        "mute": "M",
        "night_mode": "",
        "cycle_aspect": "A",
        "cycle_crop": "",
        "speed_down": "Shift+,",
        "speed_up": "Shift+.",
        "speed_reset": "0",
        "cycle_audio": "B",
        "cycle_sub": "C",
        "cycle_sub_sec": "Shift+C",
        "sub_delay_down": "G",
        "sub_delay_up": "H",
        "audio_delay_down": "",
        "audio_delay_up": "",
        "add_bookmark": "Ctrl+B",
        "toggle_stats": "I",
        "frame_step": ".",
        "cycle_loop": "Shift+L",
        "cycle_ab_loop": "",
    },
    "mpv": {
        "fullscreen": "F",
        "pip": "Alt+P",
        "screen_lock": "",
        "play_pause": "P",
        "seek_back": "Left",
        "seek_forward": "Right",
        "seek_back_fine": "Shift+Left",
        "seek_forward_fine": "Shift+Right",
        "seek_back_long": "Down",
        "seek_forward_long": "Up",
        "prev_chapter": "PgUp",
        "next_chapter": "PgDown",
        "prev_video": "<",
        "next_video": ">",
        "volume_up": "0",
        "volume_down": "9",
        "mute": "M",
        "night_mode": "",
        "cycle_aspect": "A",
        "cycle_crop": "C",
        "speed_down": "[",
        "speed_up": "]",
        "speed_reset": "Backspace",
        "cycle_audio": "#",
        "cycle_sub": "J",
        "cycle_sub_sec": "Shift+J",
        "sub_delay_down": "Z",
        "sub_delay_up": "X",
        "audio_delay_down": "Ctrl+-",
        "audio_delay_up": "Ctrl+=",
        "add_bookmark": "Ctrl+B",
        "toggle_stats": "I",
        "frame_step": ".",
        "cycle_loop": "L",
        "cycle_ab_loop": "Shift+L",
    },
}


def normalize_preset_id(preset_id: str | None) -> str:
    key = (preset_id or "").strip().lower()
    return key if key in SHORTCUT_PRESETS else DEFAULT_SHORTCUT_PRESET


def normalize_key_sequence(seq: str | None) -> str:
    raw = (seq or "").strip()
    if not raw:
        return ""
    parsed = QKeySequence.fromString(raw, QKeySequence.SequenceFormat.PortableText)
    return parsed.toString(QKeySequence.SequenceFormat.PortableText) if not parsed.isEmpty() else raw


def resolve_shortcuts(
    preset_id: str | None,
    overrides: dict[str, str] | None = None,
) -> dict[str, str]:
    """Return effective action_id -> key sequence map for a preset + user overrides."""
    base = dict(SHORTCUT_PRESETS[normalize_preset_id(preset_id)])
    if overrides:
        valid_ids = {a.id for a in SHORTCUT_ACTIONS}
        for action_id, key_str in overrides.items():
            if action_id in valid_ids:
                base[action_id] = normalize_key_sequence(key_str)
    return base


def find_shortcut_conflicts(bindings: dict[str, str]) -> dict[str, list[str]]:
    """Return normalized key -> [action_ids] for any duplicate non-empty bindings."""
    by_key: dict[str, list[str]] = defaultdict(list)
    for action_id, raw_key in bindings.items():
        norm = normalize_key_sequence(raw_key).lower()
        if not norm:
            continue
        by_key[norm].append(action_id)
    return {k: ids for k, ids in by_key.items() if len(ids) > 1}


def load_shortcut_config(db: Any) -> tuple[str, dict[str, str]]:
    preset_id = normalize_preset_id(
        db.get_setting(SHORTCUT_PRESET_SETTING_KEY, DEFAULT_SHORTCUT_PRESET)
    )
    raw = db.get_setting(SHORTCUT_OVERRIDES_SETTING_KEY, "{}")
    overrides: dict[str, str] = {}
    if raw:
        try:
            data = json.loads(raw)
            if isinstance(data, dict):
                overrides = {str(k): str(v) for k, v in data.items()}
        except (TypeError, ValueError):
            overrides = {}
    return preset_id, overrides


def save_shortcut_config(db: Any, preset_id: str, overrides: dict[str, str]) -> tuple[str, dict[str, str]]:
    norm_preset = normalize_preset_id(preset_id)
    base = SHORTCUT_PRESETS[norm_preset]
    clean_overrides: dict[str, str] = {}
    valid_ids = {a.id for a in SHORTCUT_ACTIONS}
    for action_id, key_str in overrides.items():
        if action_id not in valid_ids:
            continue
        norm_key = normalize_key_sequence(key_str)
        if norm_key != normalize_key_sequence(base.get(action_id, "")):
            clean_overrides[action_id] = norm_key
    db.set_setting(SHORTCUT_PRESET_SETTING_KEY, norm_preset)
    db.set_setting(SHORTCUT_OVERRIDES_SETTING_KEY, json.dumps(clean_overrides))
    return norm_preset, clean_overrides


class ShortcutsDialog(QDialog):
    """Shortcut preset selector & custom click-to-rebind dialog with conflict warnings."""

    def __init__(
        self,
        db: Any,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Keyboard Shortcuts")
        icon_path = get_app_icon_path()
        if icon_path is not None:
            self.setWindowIcon(QIcon(str(icon_path)))
        self.resize(580, 620)
        self.setMinimumWidth(520)
        self._db = db
        self._preset_id, self._overrides = load_shortcut_config(db)
        self._edits: dict[str, QKeySequenceEdit] = {}
        self._updating = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(12)

        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(QLabel("Preset:"))
        self.preset_combo = QComboBox()
        for pid, lbl in PRESET_LABELS.items():
            self.preset_combo.addItem(lbl, pid)
        idx = self.preset_combo.findData(self._preset_id)
        if idx >= 0:
            self.preset_combo.setCurrentIndex(idx)
        self.preset_combo.currentIndexChanged.connect(self._on_preset_changed)
        top.addWidget(self.preset_combo)
        top.addStretch(1)

        self.reset_btn = QPushButton("Reset to Preset")
        self.reset_btn.clicked.connect(self._on_reset_to_preset)
        top.addWidget(self.reset_btn)
        layout.addLayout(top)

        note = QLabel(
            "Hold Space always switches temporarily to 2.0x speed (tap = Play/Pause). "
            "Shortcuts are automatically disabled while typing in search bars or dialogs."
        )
        note.setObjectName("mutedLabel")
        note.setWordWrap(True)
        layout.addWidget(note)

        self.conflict_banner = QLabel("")
        self.conflict_banner.setObjectName("badgeWarn")
        self.conflict_banner.setWordWrap(True)
        self.conflict_banner.setVisible(False)
        layout.addWidget(self.conflict_banner)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        container = QWidget()
        rows = QVBoxLayout(container)
        rows.setContentsMargins(6, 6, 6, 6)
        rows.setSpacing(6)

        last_cat = None
        for spec in SHORTCUT_ACTIONS:
            if spec.category != last_cat:
                cat_lbl = QLabel(spec.category)
                cat_lbl.setObjectName("sectionTitle")
                cat_lbl.setStyleSheet("padding-top: 6px; padding-bottom: 2px;")
                rows.addWidget(cat_lbl)
                last_cat = spec.category

            row_card = QFrame()
            row_card.setObjectName("card")
            r_lay = QHBoxLayout(row_card)
            r_lay.setContentsMargins(10, 6, 10, 6)
            r_lay.setSpacing(8)

            lbl = QLabel(spec.label)
            r_lay.addWidget(lbl, 1)

            edit = QKeySequenceEdit()
            edit.setFixedWidth(150)
            edit.keySequenceChanged.connect(self._refresh_conflicts)
            self._edits[spec.id] = edit
            r_lay.addWidget(edit)

            clear_btn = QPushButton("Clear")
            clear_btn.setFixedWidth(56)
            clear_btn.clicked.connect(lambda _c, e=edit: e.clear())
            r_lay.addWidget(clear_btn)
            rows.addWidget(row_card)

        rows.addStretch(1)
        scroll.setWidget(container)
        layout.addWidget(scroll, 1)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        self.save_btn = QPushButton("Save Shortcuts")
        self.save_btn.setObjectName("primaryBtn")
        self.save_btn.clicked.connect(self._save_and_accept)
        btn_row.addWidget(cancel_btn)
        btn_row.addWidget(self.save_btn)
        layout.addLayout(btn_row)

        self._apply_bindings_to_ui(resolve_shortcuts(self._preset_id, self._overrides))

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        apply_dark_titlebar(int(self.winId()))

    def current_bindings(self) -> dict[str, str]:
        return {
            action_id: normalize_key_sequence(
                edit.keySequence().toString(QKeySequence.SequenceFormat.PortableText)
            )
            for action_id, edit in self._edits.items()
        }

    def _apply_bindings_to_ui(self, bindings: dict[str, str]) -> None:
        self._updating = True
        try:
            for action_id, edit in self._edits.items():
                seq = bindings.get(action_id, "")
                edit.setKeySequence(
                    QKeySequence.fromString(seq, QKeySequence.SequenceFormat.PortableText)
                    if seq
                    else QKeySequence()
                )
        finally:
            self._updating = False
        self._refresh_conflicts()

    def _on_preset_changed(self) -> None:
        self._preset_id = str(self.preset_combo.currentData() or DEFAULT_SHORTCUT_PRESET)
        self._overrides = {}
        self._apply_bindings_to_ui(resolve_shortcuts(self._preset_id))

    def _on_reset_to_preset(self) -> None:
        self._overrides = {}
        self._apply_bindings_to_ui(resolve_shortcuts(self._preset_id))

    def _refresh_conflicts(self) -> None:
        if self._updating:
            return
        bindings = self.current_bindings()
        conflicts = find_shortcut_conflicts(bindings)
        colliding_ids = {aid for ids in conflicts.values() for aid in ids}
        for action_id, edit in self._edits.items():
            if action_id in colliding_ids:
                edit.setStyleSheet("border: 1px solid #F5A623;")
            else:
                edit.setStyleSheet("")
        if conflicts:
            label_map = {a.id: a.label for a in SHORTCUT_ACTIONS}
            parts = [
                f"{key.upper()}: {', '.join(label_map.get(i, i) for i in ids)}"
                for key, ids in list(conflicts.items())[:3]
            ]
            self.conflict_banner.setText("Duplicate key conflict — " + " | ".join(parts))
            self.conflict_banner.setVisible(True)
        else:
            self.conflict_banner.setVisible(False)

    def _save_and_accept(self) -> None:
        save_shortcut_config(self._db, self._preset_id, self.current_bindings())
        self.accept()
