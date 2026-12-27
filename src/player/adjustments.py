"""Video picture adjustment and multi-band audio equalizer models & persistence."""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass
from typing import Any

log = logging.getLogger(__name__)

# Setting keys in SQLite `settings` table
VIDEO_ADJUSTMENTS_SETTING_KEY = "video_adjustments"
AUDIO_EQ_SETTING_KEY = "audio_equalizer"
BACKGROUND_AUDIO_SETTING_KEY = "background_audio_enabled"
AUTO_PIP_ON_MINIMIZE_SETTING_KEY = "auto_pip_on_minimize"

# Video adjustment bounds (matching libmpv brightness/contrast/saturation/gamma)
VIDEO_ADJ_MIN = -100
VIDEO_ADJ_MAX = 100

# Audio equalizer band configuration (10-band ISO octave centers in Hz)
EQ_BAND_FREQUENCIES: tuple[int, ...] = (31, 62, 125, 250, 500, 1000, 2000, 4000, 8000, 16000)
EQ_BAND_LABELS: tuple[str, ...] = ("31", "62", "125", "250", "500", "1K", "2K", "4K", "8K", "16K")
EQ_GAIN_MIN = -12
EQ_GAIN_MAX = 12
EQ_FILTER_LABEL = "mx_eq"

# Preset definitions (band gains in dB matching EQ_BAND_FREQUENCIES order)
EQ_PRESETS: dict[str, tuple[int, ...]] = {
    "Flat": (0, 0, 0, 0, 0, 0, 0, 0, 0, 0),
    "Movie": (4, 3, 2, 0, -1, 0, 1, 3, 3, 2),
    "Voice Clarity": (-4, -3, -2, 0, 2, 4, 4, 2, 0, -1),
    "Bass Boost": (7, 6, 4, 2, 0, 0, 0, 0, 0, 0),
}
EQ_PRESET_NAMES: tuple[str, ...] = tuple(EQ_PRESETS.keys())


def _clamp_int(value: Any, low: int, high: int, default: int = 0) -> int:
    try:
        num = int(round(float(value)))
    except (TypeError, ValueError):
        return default
    return max(low, min(high, num))


@dataclass(slots=True, frozen=True)
class VideoAdjustments:
    """Video picture adjustment settings applied live to libmpv."""

    brightness: int = 0
    contrast: int = 0
    saturation: int = 0
    gamma: int = 0

    def normalized(self) -> VideoAdjustments:
        return VideoAdjustments(
            brightness=_clamp_int(self.brightness, VIDEO_ADJ_MIN, VIDEO_ADJ_MAX),
            contrast=_clamp_int(self.contrast, VIDEO_ADJ_MIN, VIDEO_ADJ_MAX),
            saturation=_clamp_int(self.saturation, VIDEO_ADJ_MIN, VIDEO_ADJ_MAX),
            gamma=_clamp_int(self.gamma, VIDEO_ADJ_MIN, VIDEO_ADJ_MAX),
        )

    @property
    def is_default(self) -> bool:
        s = self.normalized()
        return s.brightness == 0 and s.contrast == 0 and s.saturation == 0 and s.gamma == 0

    @property
    def is_night_mode(self) -> bool:
        return self.normalized() == NIGHT_MODE_ADJUSTMENTS

    def to_mpv_properties(self) -> dict[str, int]:
        s = self.normalized()
        return {
            "brightness": s.brightness,
            "contrast": s.contrast,
            "saturation": s.saturation,
            "gamma": s.gamma,
        }

    def to_dict(self) -> dict[str, int]:
        return asdict(self.normalized())

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> VideoAdjustments:
        if not isinstance(data, dict):
            return cls()
        return cls(
            brightness=_clamp_int(data.get("brightness", 0), VIDEO_ADJ_MIN, VIDEO_ADJ_MAX),
            contrast=_clamp_int(data.get("contrast", 0), VIDEO_ADJ_MIN, VIDEO_ADJ_MAX),
            saturation=_clamp_int(data.get("saturation", 0), VIDEO_ADJ_MIN, VIDEO_ADJ_MAX),
            gamma=_clamp_int(data.get("gamma", 0), VIDEO_ADJ_MIN, VIDEO_ADJ_MAX),
        )


# Night Mode: softer brightness/contrast/saturation with lifted gamma to preserve shadow detail
NIGHT_MODE_ADJUSTMENTS = VideoAdjustments(
    brightness=-12,
    contrast=-10,
    saturation=-15,
    gamma=12,
)


@dataclass(slots=True, frozen=True)
class AudioEqualizer:
    """10-band graphic equalizer model serialized to libmpv `lavfi=[equalizer=...]`."""

    gains: tuple[int, ...] = (0,) * len(EQ_BAND_FREQUENCIES)

    def normalized(self) -> AudioEqualizer:
        count = len(EQ_BAND_FREQUENCIES)
        items = list(self.gains[:count])
        while len(items) < count:
            items.append(0)
        return AudioEqualizer(
            gains=tuple(_clamp_int(g, EQ_GAIN_MIN, EQ_GAIN_MAX) for g in items)
        )

    @property
    def is_flat(self) -> bool:
        return all(g == 0 for g in self.normalized().gains)

    @property
    def preset_name(self) -> str:
        norm_gains = self.normalized().gains
        for name, preset_gains in EQ_PRESETS.items():
            if norm_gains == preset_gains:
                return name
        return "Custom"

    def with_band(self, index: int, gain_db: int) -> AudioEqualizer:
        gains = list(self.normalized().gains)
        if 0 <= index < len(gains):
            gains[index] = _clamp_int(gain_db, EQ_GAIN_MIN, EQ_GAIN_MAX)
        return AudioEqualizer(gains=tuple(gains))

    @classmethod
    def from_preset(cls, name: str) -> AudioEqualizer:
        gains = EQ_PRESETS.get(name, EQ_PRESETS["Flat"])
        return cls(gains=tuple(gains))

    def build_lavfi_graph(self) -> str:
        """Build comma-separated FFmpeg equalizer filter chain for non-zero bands."""
        parts: list[str] = []
        for freq, gain in zip(EQ_BAND_FREQUENCIES, self.normalized().gains):
            if gain != 0:
                parts.append(f"equalizer=f={freq}:t=o:w=1:g={gain}")
        return ",".join(parts)

    def build_af_entry(self) -> str | None:
        """Return labeled libmpv af entry (`@mx_eq:lavfi=[...]`) or None when flat."""
        graph = self.build_lavfi_graph()
        if not graph:
            return None
        return f"@{EQ_FILTER_LABEL}:lavfi=[{graph}]"

    def to_dict(self) -> dict[str, Any]:
        norm = self.normalized()
        return {
            "preset": norm.preset_name,
            "bands": {str(freq): gain for freq, gain in zip(EQ_BAND_FREQUENCIES, norm.gains)},
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> AudioEqualizer:
        if not isinstance(data, dict):
            return cls()
        raw_bands = data.get("bands")
        if isinstance(raw_bands, dict):
            gains = tuple(
                _clamp_int(raw_bands.get(str(freq), 0), EQ_GAIN_MIN, EQ_GAIN_MAX)
                for freq in EQ_BAND_FREQUENCIES
            )
            return cls(gains=gains)
        if isinstance(raw_bands, list):
            return cls(gains=tuple(_clamp_int(g, EQ_GAIN_MIN, EQ_GAIN_MAX) for g in raw_bands)).normalized()
        preset = data.get("preset")
        if isinstance(preset, str) and preset in EQ_PRESETS:
            return cls.from_preset(preset)
        return cls()


def load_video_adjustments(db: Any) -> VideoAdjustments:
    """Load persisted VideoAdjustments from the SQLite settings table."""
    raw = db.get_setting(VIDEO_ADJUSTMENTS_SETTING_KEY, "")
    if not raw:
        return VideoAdjustments()
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        log.warning("Invalid video_adjustments setting JSON, using defaults: %s", exc)
        return VideoAdjustments()
    return VideoAdjustments.from_dict(parsed)


def save_video_adjustments(db: Any, adjustments: VideoAdjustments) -> None:
    """Persist VideoAdjustments to the SQLite settings table (main thread)."""
    db.set_setting(VIDEO_ADJUSTMENTS_SETTING_KEY, json.dumps(adjustments.normalized().to_dict()))


def load_audio_equalizer(db: Any) -> AudioEqualizer:
    """Load persisted AudioEqualizer from the SQLite settings table."""
    raw = db.get_setting(AUDIO_EQ_SETTING_KEY, "")
    if not raw:
        return AudioEqualizer()
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        log.warning("Invalid audio_equalizer setting JSON, using Flat: %s", exc)
        return AudioEqualizer()
    return AudioEqualizer.from_dict(parsed)


def save_audio_equalizer(db: Any, equalizer: AudioEqualizer) -> None:
    """Persist AudioEqualizer to the SQLite settings table (main thread)."""
    db.set_setting(AUDIO_EQ_SETTING_KEY, json.dumps(equalizer.normalized().to_dict()))
