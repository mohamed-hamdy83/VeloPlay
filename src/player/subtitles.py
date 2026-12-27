"""Subtitle discovery, styling model, and persistence helpers."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

# Extensions auto-loaded alongside a matching video file.
AUTO_SUB_EXTENSIONS = (".srt", ".ass", ".vtt")
_AUTO_SUB_PRIORITY = {ext: idx for idx, ext in enumerate(AUTO_SUB_EXTENSIONS)}

SUBTITLE_STYLE_SETTING_KEY = "subtitle_style"

_HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
_SAFE_NAME_RE = re.compile(r'[<>:"/\\|?*]+')
_LANG_TOKEN_RE = re.compile(r"^[a-z]{2,3}(?:-[a-z]{2,4})?$", re.IGNORECASE)


def sanitize_hex_color(value: str, fallback: str = "#FFFFFF") -> str:
    """Return an uppercase '#RRGGBB' color string."""
    s = str(value or "").strip()
    if _HEX_COLOR_RE.match(s):
        return s.upper()
    return fallback


def rgb_to_argb(hex_rgb: str, alpha_pct: int = 100) -> str:
    """Convert '#RRGGBB' + opacity percentage (0–100) to mpv '#AARRGGBB'."""
    clean = sanitize_hex_color(hex_rgb, "#FFFFFF")[1:]
    clamped = max(0, min(100, int(alpha_pct)))
    alpha = int(round((clamped / 100.0) * 255))
    return f"#{alpha:02X}{clean}"


@dataclass(slots=True)
class SubtitleStyle:
    """User-configurable subtitle styling & vertical placement applied live to libmpv."""

    font_family: str = "Segoe UI"
    font_size: int = 44
    text_color: str = "#FFFFFF"
    outline_size: float = 2.0
    shadow_offset: float = 1.0
    bg_box_opacity: int = 0  # 0% = outline/shadow; 1–100% = dark background box
    margin_y: int = 34
    override_ass: bool = False

    def normalized(self) -> SubtitleStyle:
        """Return a copy with all fields safely clamped to supported ranges."""
        return SubtitleStyle(
            font_family=(str(self.font_family or "").strip() or "Segoe UI"),
            font_size=max(20, min(90, int(self.font_size))),
            text_color=sanitize_hex_color(self.text_color, "#FFFFFF"),
            outline_size=max(0.0, min(6.0, round(float(self.outline_size), 1))),
            shadow_offset=max(0.0, min(6.0, round(float(self.shadow_offset), 1))),
            bg_box_opacity=max(0, min(100, int(self.bg_box_opacity))),
            margin_y=max(0, min(200, int(self.margin_y))),
            override_ass=bool(self.override_ass),
        )

    def to_mpv_properties(self) -> dict[str, Any]:
        """Translate style settings into libmpv property names and values."""
        s = self.normalized()
        border_style = "background-box" if s.bg_box_opacity > 0 else "outline-and-shadow"
        back_alpha = s.bg_box_opacity if s.bg_box_opacity > 0 else 0
        return {
            "sub_font": s.font_family,
            "sub_font_size": float(s.font_size),
            "sub_color": rgb_to_argb(s.text_color, 100),
            "sub_border_size": s.outline_size,
            "sub_border_color": "#FF000000",
            "sub_shadow_offset": s.shadow_offset,
            "sub_shadow_color": "#AF000000",
            "sub_border_style": border_style,
            "sub_back_color": rgb_to_argb("#000000", back_alpha),
            "sub_margin_y": s.margin_y,
            "sub_ass_override": "force" if s.override_ass else "scale",
        }

    def to_dict(self) -> dict[str, Any]:
        return asdict(self.normalized())

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> SubtitleStyle:
        if not isinstance(data, dict):
            return cls()
        try:
            return cls(
                font_family=str(data.get("font_family", "Segoe UI")),
                font_size=int(data.get("font_size", 44)),
                text_color=str(data.get("text_color", "#FFFFFF")),
                outline_size=float(data.get("outline_size", 2.0)),
                shadow_offset=float(data.get("shadow_offset", 1.0)),
                bg_box_opacity=int(data.get("bg_box_opacity", 0)),
                margin_y=int(data.get("margin_y", 34)),
                override_ass=bool(data.get("override_ass", False)),
            ).normalized()
        except (TypeError, ValueError):
            return cls()


def load_subtitle_style(db: Any) -> SubtitleStyle:
    """Load SubtitleStyle from the SQLite settings table."""
    raw = db.get_setting(SUBTITLE_STYLE_SETTING_KEY, "")
    if not raw:
        return SubtitleStyle()
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        log.warning("Invalid subtitle_style setting JSON, using defaults: %s", exc)
        return SubtitleStyle()
    return SubtitleStyle.from_dict(parsed)


def save_subtitle_style(db: Any, style: SubtitleStyle) -> None:
    """Persist SubtitleStyle to the SQLite settings table (call on main thread)."""
    db.set_setting(SUBTITLE_STYLE_SETTING_KEY, json.dumps(style.normalized().to_dict()))


def discover_matching_subtitles(video_path: str | Path) -> list[Path]:
    """Find external .srt/.ass/.vtt files matching the video stem in its folder.

    Matches exact stem ('Movie.srt') or delimited variants ('Movie.en.srt',
    'Movie_eng.ass', 'Movie-sdh.vtt') while avoiding false prefix matches such
    as 'Episode_1' matching 'Episode_10.srt'.
    """
    vp = Path(video_path)
    parent = vp.parent
    if not parent.is_dir():
        return []

    stem_cf = vp.stem.casefold()
    matches: list[tuple[int, int, str, Path]] = []

    try:
        entries = list(parent.iterdir())
    except OSError:
        return []

    for entry in entries:
        if not entry.is_file():
            continue
        ext_cf = entry.suffix.lower()
        if ext_cf not in _AUTO_SUB_PRIORITY:
            continue
        entry_stem_cf = entry.stem.casefold()
        if entry_stem_cf == stem_cf:
            exact_rank = 0
        elif entry_stem_cf.startswith(stem_cf) and entry_stem_cf[len(stem_cf)] in (".", "_", "-"):
            exact_rank = 1
        else:
            continue
        matches.append((exact_rank, _AUTO_SUB_PRIORITY[ext_cf], entry.name.casefold(), entry.resolve()))

    matches.sort(key=lambda item: (item[0], item[1], item[2]))
    return [item[3] for item in matches]


def guess_subtitle_lang(video_path: str | Path, sub_path: str | Path) -> str | None:
    """Extract an optional language tag from a matching subtitle filename."""
    v_stem = Path(video_path).stem.casefold()
    s_stem = Path(sub_path).stem
    if not s_stem.casefold().startswith(v_stem):
        return None
    remainder = s_stem[len(v_stem):].lstrip("._- ")
    if not remainder:
        return None
    for part in re.split(r"[._\- ]+", remainder):
        token = part.strip()
        if token.casefold() in ("forced", "sdh", "hi", "cc", "default", "full", "sub"):
            continue
        if _LANG_TOKEN_RE.match(token):
            return token.lower()
    return None


def build_subtitle_save_path(video_path: str | Path, lang: str = "en", ext: str = ".srt") -> Path:
    """Build a collision-safe subtitle output path next to the video."""
    vp = Path(video_path).resolve()
    clean_lang = _SAFE_NAME_RE.sub("", str(lang or "en")).strip(" ._") or "en"
    clean_ext = ext if ext.startswith(".") else f".{ext}"
    if clean_ext.lower() not in (".srt", ".ass", ".ssa", ".vtt", ".sub"):
        clean_ext = ".srt"
    candidate = vp.with_name(f"{vp.stem}.{clean_lang.lower()}{clean_ext.lower()}")
    idx = 2
    while candidate.exists():
        candidate = vp.with_name(f"{vp.stem}.{clean_lang.lower()}_{idx}{clean_ext.lower()}")
        idx += 1
    return candidate
