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
AUDIO_NORM_SETTING_KEY = "audio_normalize_enabled"
BACKGROUND_AUDIO_SETTING_KEY = "background_audio_enabled"
AUTO_PIP_ON_MINIMIZE_SETTING_KEY = "auto_pip_on_minimize"

# Audio normalization filter (coexists with @velo_eq / @mx_eq without overwriting them)
NORM_FILTER_LABEL = "velo_norm"
NORM_FILTER_SPEC = "lavfi=[dynaudnorm=f=150:g=15]"
NORM_FILTER_ENTRY = f"@{NORM_FILTER_LABEL}:{NORM_FILTER_SPEC}"

# Video adjustment bounds (matching libmpv brightness/contrast/saturation/gamma)
VIDEO_ADJ_MIN = -100
VIDEO_ADJ_MAX = 100

# Audio equalizer band configuration (10-band ISO octave centers in Hz)
EQ_BAND_FREQUENCIES: tuple[int, ...] = (31, 62, 125, 250, 500, 1000, 2000, 4000, 8000, 16000)
EQ_BAND_LABELS: tuple[str, ...] = ("31", "62", "125", "250", "500", "1K", "2K", "4K", "8K", "16K")
EQ_GAIN_MIN = -12
EQ_GAIN_MAX = 12
EQ_FILTER_LABEL = "velo_eq"
EQ_PREAMP_THRESHOLD_DB = 3
EQ_PREAMP_SLOPE = 0.4
EQ_PREAMP_MAX_DB = 4.5
EQ_LIMITER_THRESHOLD_DB = 4

# Preset definitions (band gains in dB matching EQ_BAND_FREQUENCIES order)
EQ_PRESETS: dict[str, tuple[int, ...]] = {
    "Flat": (0, 0, 0, 0, 0, 0, 0, 0, 0, 0),
    "Bass Boost": (8, 10, 7, 3, 0, -1, -1, 0, 1, 2),
    "Vocal/Dialogue": (-9, -8, -5, -1, 3, 7, 8, 5, 0, -4),
    "Cinema": (7, 6, 4, 1, -2, 1, 3, 5, 6, 4),
    "Rock": (6, 5, 3, 0, -2, -1, 2, 5, 6, 5),
    "Pop": (3, 4, 2, 0, 2, 3, 3, 2, 4, 5),
    "Treble Boost": (-2, -2, -1, 0, 0, 1, 4, 7, 9, 10),
}
EQ_PRESET_NAMES: tuple[str, ...] = tuple(EQ_PRESETS.keys())

_EQ_PRESET_ALIASES: dict[str, str] = {
    "Movie": "Cinema",
    "Voice Clarity": "Vocal/Dialogue",
}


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
    enabled: bool = True

    def normalized(self) -> AudioEqualizer:
        count = len(EQ_BAND_FREQUENCIES)
        items = list(self.gains[:count])
        while len(items) < count:
            items.append(0)
        return AudioEqualizer(
            gains=tuple(_clamp_int(g, EQ_GAIN_MIN, EQ_GAIN_MAX) for g in items),
            enabled=bool(self.enabled),
        )

    @property
    def is_flat(self) -> bool:
        return all(g == 0 for g in self.normalized().gains)

    @property
    def is_active(self) -> bool:
        norm = self.normalized()
        return norm.enabled and not norm.is_flat

    @property
    def preamp_db(self) -> float:
        """Automatic negative headroom compensation when positive gains are high."""
        norm = self.normalized()
        if not norm.enabled:
            return 0.0
        max_pos = max(0, max(norm.gains))
        if max_pos < EQ_PREAMP_THRESHOLD_DB:
            return 0.0
        return -round(min(max_pos * EQ_PREAMP_SLOPE, EQ_PREAMP_MAX_DB), 1)

    @property
    def preset_name(self) -> str:
        norm_gains = self.normalized().gains
        for name, preset_gains in EQ_PRESETS.items():
            if norm_gains == preset_gains:
                return name
        return "Custom"

    def with_band(self, index: int, gain_db: int) -> AudioEqualizer:
        norm = self.normalized()
        gains = list(norm.gains)
        if 0 <= index < len(gains):
            gains[index] = _clamp_int(gain_db, EQ_GAIN_MIN, EQ_GAIN_MAX)
        return AudioEqualizer(gains=tuple(gains), enabled=norm.enabled)

    def with_enabled(self, enabled: bool) -> AudioEqualizer:
        norm = self.normalized()
        return AudioEqualizer(gains=norm.gains, enabled=bool(enabled))

    @classmethod
    def from_preset(cls, name: str, *, enabled: bool = True) -> AudioEqualizer:
        canonical = _EQ_PRESET_ALIASES.get(name, name)
        gains = EQ_PRESETS.get(canonical, EQ_PRESETS["Flat"])
        return cls(gains=tuple(gains), enabled=bool(enabled))

    def build_lavfi_graph(self) -> str:
        """Build comma-separated FFmpeg equalizer filter chain with headroom & soft limiter."""
        norm = self.normalized()
        if not norm.enabled:
            return ""
        band_parts = [
            f"equalizer=f={freq}:t=o:w=1:g={gain}"
            for freq, gain in zip(EQ_BAND_FREQUENCIES, norm.gains)
            if gain != 0
        ]
        if not band_parts:
            return ""
        parts: list[str] = []
        preamp = norm.preamp_db
        if preamp < 0.0:
            parts.append(f"volume={preamp:g}dB")
        parts.extend(band_parts)
        if max(norm.gains) >= EQ_LIMITER_THRESHOLD_DB:
            parts.append("alimiter=limit=0.95:attack=5:release=50:level=false")
        return ",".join(parts)

    def build_af_entry(self) -> str | None:
        """Return labeled libmpv af entry (`@velo_eq:lavfi=[...]`) or None when flat/disabled."""
        graph = self.build_lavfi_graph()
        if not graph:
            return None
        return f"@{EQ_FILTER_LABEL}:lavfi=[{graph}]"

    def to_dict(self) -> dict[str, Any]:
        norm = self.normalized()
        return {
            "enabled": norm.enabled,
            "preset": norm.preset_name,
            "bands": {str(freq): gain for freq, gain in zip(EQ_BAND_FREQUENCIES, norm.gains)},
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> AudioEqualizer:
        if not isinstance(data, dict):
            return cls()
        enabled = bool(data.get("enabled", True))
        raw_bands = data.get("bands")
        if isinstance(raw_bands, dict):
            gains = tuple(
                _clamp_int(raw_bands.get(str(freq), 0), EQ_GAIN_MIN, EQ_GAIN_MAX)
                for freq in EQ_BAND_FREQUENCIES
            )
            return cls(gains=gains, enabled=enabled)
        if isinstance(raw_bands, list):
            return cls(
                gains=tuple(_clamp_int(g, EQ_GAIN_MIN, EQ_GAIN_MAX) for g in raw_bands),
                enabled=enabled,
            ).normalized()
        preset = data.get("preset")
        if isinstance(preset, str):
            canonical = _EQ_PRESET_ALIASES.get(preset, preset)
            if canonical in EQ_PRESETS:
                return cls.from_preset(canonical, enabled=enabled)
        return cls(enabled=enabled)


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


def load_audio_normalize(db: Any) -> bool:
    """Load persisted dialogue/loudness normalization toggle from SQLite settings."""
    return db.get_setting(AUDIO_NORM_SETTING_KEY, "0") != "0"


def save_audio_normalize(db: Any, enabled: bool) -> None:
    """Persist dialogue/loudness normalization toggle to SQLite settings (main thread)."""
    db.set_setting(AUDIO_NORM_SETTING_KEY, "1" if enabled else "0")
