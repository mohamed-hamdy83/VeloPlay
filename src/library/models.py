"""Data models and display formatting helpers for the media library."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re

from src.config import SUBTITLE_EXTENSIONS, VIDEO_EXTENSIONS

WATCHED_THRESHOLD = 0.90

_KNOWN_MEDIA_EXTS = VIDEO_EXTENSIONS | SUBTITLE_EXTENSIONS
_SPACE_RE = re.compile(r"\s+")
_CRC32_TAG_RE = re.compile(r"\[[0-9A-Fa-f]{8}\]")
_BRACKET_RE = re.compile(r"\[([^\[\]]+)\]")
_LEADING_GROUP_RE = re.compile(r"^\s*\[[^\[\]]+\]\s*")
_SXXEXX_RE = re.compile(
    r"(?:^|[\s._\-\[\(])S(?P<season>\d{1,2})[.\-_ ]*E(?P<episode>\d{1,3})"
    r"(?:[.\-_ ]*E?(?P<episode_end>\d{2,3}))?(?=$|[\s._\-\]\)])",
    re.IGNORECASE,
)
_NXNN_RE = re.compile(
    r"(?:^|[\s._\-\[\(])(?P<season>\d{1,2})x(?P<episode>\d{2,3})(?=$|[\s._\-\]\)])",
    re.IGNORECASE,
)
_YEAR_PAREN_RE = re.compile(r"\(\s*(?P<year>(?:19|20)\d{2})\s*\)")
_YEAR_TRAIL_RE = re.compile(r"(?<=\S)\s+(?P<year>(?:19|20)\d{2})(?=$|\s+[\-–—]|\s*\(|\s*\[|\s)")
_PROTECTED_TOKENS = (
    ("H.264", "H\x00264"),
    ("h.264", "H\x00264"),
    ("H.265", "H\x00265"),
    ("h.265", "H\x00265"),
    ("x.264", "x\x00264"),
    ("x.265", "x\x00265"),
    ("DDP5.1", "DDP5\x001"),
    ("DD+5.1", "DD+5\x001"),
    ("DD5.1", "DD5\x001"),
    ("7.1", "7\x001"),
    ("5.1", "5\x001"),
    ("2.0", "2\x000"),
)
_METADATA_START_RE = re.compile(
    r"(?:^|[\s\-–—(\[])(?P<token>"
    r"2160p|1440p|1080p|720p|480p|360p|4k|uhd|"
    r"hdr10\+|hdr10|hdr|dolby\s+vision|dovi|dv|"
    r"blu[- ]?ray|bdrip|brrip|web[- ]?dl|webdl|web[- ]?rip|hdtv|dvdrip|remux|"
    r"x\.?265|x\.?264|h\.?265|h\.?264|hevc|av1|"
    r"10[- ]?bit|8[- ]?bit|"
    r"truehd|atmos|dts[- ]?hd|dts|ddp\s*5\.1|dd\+?\s*5\.1|eac3|ac3|aac|flac|"
    r"proper|repack|extended|unrated|imax|subbed|dubbed|dual\s+audio|multi"
    r")(?=$|[\s\-–—)\]/,+])",
    re.IGNORECASE,
)
_BADGE_PATTERNS: tuple[tuple[re.Pattern[str], str, int], ...] = (
    (re.compile(r"\b(?:2160p|4k|uhd)\b", re.IGNORECASE), "4K", 10),
    (re.compile(r"\b1440p\b", re.IGNORECASE), "1440p", 10),
    (re.compile(r"\b1080p\b", re.IGNORECASE), "1080p", 10),
    (re.compile(r"\b720p\b", re.IGNORECASE), "720p", 10),
    (re.compile(r"\b480p\b", re.IGNORECASE), "480p", 10),
    (re.compile(r"\b360p\b", re.IGNORECASE), "360p", 10),
    (re.compile(r"\bhdr10\+", re.IGNORECASE), "HDR10+", 20),
    (re.compile(r"\bhdr10\b", re.IGNORECASE), "HDR10", 20),
    (re.compile(r"\bhdr\b", re.IGNORECASE), "HDR", 20),
    (re.compile(r"\b(?:dolby\s+vision|dovi|dv)\b", re.IGNORECASE), "DV", 21),
    (re.compile(r"\bremux\b", re.IGNORECASE), "Remux", 30),
    (re.compile(r"\bblu[- ]?ray\b", re.IGNORECASE), "BluRay", 30),
    (re.compile(r"\bbdrip\b", re.IGNORECASE), "BDRip", 30),
    (re.compile(r"\bbrrip\b", re.IGNORECASE), "BRRip", 30),
    (re.compile(r"\bweb[- ]?dl\b|\bwebdl\b", re.IGNORECASE), "WEB-DL", 30),
    (re.compile(r"\bweb[- ]?rip\b", re.IGNORECASE), "WEBRip", 30),
    (re.compile(r"\bhdtv\b", re.IGNORECASE), "HDTV", 30),
    (re.compile(r"\bdvdrip\b", re.IGNORECASE), "DVDRip", 30),
    (re.compile(r"\bav1\b", re.IGNORECASE), "AV1", 40),
    (re.compile(r"\bhevc\b", re.IGNORECASE), "HEVC", 40),
    (re.compile(r"\bx\.?265\b", re.IGNORECASE), "x265", 40),
    (re.compile(r"\bh\.?265\b", re.IGNORECASE), "H.265", 40),
    (re.compile(r"\bx\.?264\b", re.IGNORECASE), "x264", 40),
    (re.compile(r"\bh\.?264\b", re.IGNORECASE), "H.264", 40),
    (re.compile(r"\b10[- ]?bit\b", re.IGNORECASE), "10-bit", 45),
    (re.compile(r"\b8[- ]?bit\b", re.IGNORECASE), "8-bit", 45),
    (re.compile(r"\btruehd\b", re.IGNORECASE), "TrueHD", 50),
    (re.compile(r"\batmos\b", re.IGNORECASE), "Atmos", 51),
    (re.compile(r"\bdts[- ]?hd\b", re.IGNORECASE), "DTS-HD", 50),
    (re.compile(r"\bdts\b", re.IGNORECASE), "DTS", 50),
    (re.compile(r"\bddp\s*5\.1\b|\bdd\+\s*5\.1\b", re.IGNORECASE), "DDP5.1", 50),
    (re.compile(r"\bdd\s*5\.1\b", re.IGNORECASE), "DD5.1", 50),
    (re.compile(r"\beac3\b", re.IGNORECASE), "EAC3", 50),
    (re.compile(r"\bac3\b", re.IGNORECASE), "AC3", 50),
    (re.compile(r"\bflac\b", re.IGNORECASE), "FLAC", 50),
    (re.compile(r"\baac\b", re.IGNORECASE), "AAC", 50),
    (re.compile(r"\bimax\b", re.IGNORECASE), "IMAX", 60),
    (re.compile(r"\bextended\b", re.IGNORECASE), "Extended", 60),
    (re.compile(r"\bunrated\b", re.IGNORECASE), "Unrated", 60),
    (re.compile(r"\bdual\s+audio\b", re.IGNORECASE), "Dual Audio", 60),
)
_RES_EQUIV = {
    "2160p": "4k",
    "4k": "4k",
    "uhd": "4k",
    "1440p": "1440p",
    "1080p": "1080p",
    "720p": "720p",
    "480p": "480p",
    "360p": "360p",
}


@dataclass(frozen=True, slots=True)
class FormattedMediaTitle:
    """Non-destructive display representation parsed from a raw video filename."""

    display_title: str
    show_title: str = ""
    episode_code: str = ""
    episode_title: str = ""
    badges: tuple[str, ...] = ()
    raw_filename: str = ""


def _strip_media_extension(name: str) -> str:
    p = Path(name)
    if p.suffix.lower() in _KNOWN_MEDIA_EXTS:
        return p.stem
    return name


def _normalize_separators(text: str) -> str:
    out = text
    for raw, sentinel in _PROTECTED_TOKENS:
        out = out.replace(raw, sentinel)
    out = out.replace(".", " ").replace("_", " ")
    for raw, sentinel in _PROTECTED_TOKENS:
        canonical = raw.upper() if raw.startswith("h.") else raw
        out = out.replace(sentinel, canonical)
    return _SPACE_RE.sub(" ", out).strip()


def _extract_badges(text: str) -> list[tuple[int, str]]:
    found: list[tuple[int, str]] = []
    seen: set[str] = set()
    working = text
    # Prevent matching shorter overlapping aliases once a richer badge is captured.
    for pattern, label, order in _BADGE_PATTERNS:
        if label == "HDR" and "HDR10" in seen:
            continue
        if label == "HDR" and "HDR10+" in seen:
            continue
        if label == "HDR10" and "HDR10+" in seen:
            continue
        if label == "DTS" and "DTS-HD" in seen:
            continue
        if label == "AC3" and ("EAC3" in seen or "DD5.1" in seen or "DDP5.1" in seen):
            continue
        if label in ("x265", "H.265") and "HEVC" in seen:
            continue
        if label == "H.265" and "x265" in seen:
            continue
        if label == "H.264" and "x264" in seen:
            continue
        if pattern.search(working):
            key = label.casefold()
            if key not in seen:
                seen.add(key)
                seen.add(label)
                found.append((order, label))
    return found


def _strip_edge_punctuation(text: str) -> str:
    cleaned = _SPACE_RE.sub(" ", text).strip()
    cleaned = re.sub(r"^[\s\-–—:·•,]+", "", cleaned)
    cleaned = re.sub(r"[\s\-–—:·•,]+$", "", cleaned)
    cleaned = re.sub(r"\(\s*\)", "", cleaned)
    return _SPACE_RE.sub(" ", cleaned).strip()


def format_media_filename(filename_or_path: str | Path) -> FormattedMediaTitle:
    """Format a video filename cleanly for UI display without modifying disk paths.

    Examples:
        'The Mentalist (2008) - S06E01 - The Desert Rose.mkv'
            -> display_title='The Mentalist · S06E01 — The Desert Rose', badges=('2008',)
        'The.Mentalist.S06E01.The.Desert.Rose.1080p.WEB-DL.H.264-NTb.mkv'
            -> display_title='The Mentalist · S06E01 — The Desert Rose',
               badges=('1080p', 'WEB-DL', 'H.264')
    """
    raw_name = Path(filename_or_path).name
    if not raw_name:
        return FormattedMediaTitle(display_title="", raw_filename="")

    stem = _strip_media_extension(raw_name)
    badge_items: list[tuple[int, str]] = []

    # Strip trailing CRC32 checksum tags like [ABCDEF12]
    working = _CRC32_TAG_RE.sub(" ", stem)

    # Extract any bracketed metadata tags before dropping noise brackets
    def _consume_bracket(match: re.Match[str]) -> str:
        inner = _normalize_separators(match.group(1))
        found = _extract_badges(inner)
        if found:
            badge_items.extend(found)
            return " "
        return match.group(0)

    # Drop a leading fansub/release group tag if substantive text follows
    if _LEADING_GROUP_RE.match(working):
        without_lead = _LEADING_GROUP_RE.sub("", working, count=1)
        if without_lead.strip():
            lead_match = _LEADING_GROUP_RE.match(working)
            if lead_match is not None:
                badge_items.extend(_extract_badges(_normalize_separators(lead_match.group(0))))
            working = without_lead

    working = _BRACKET_RE.sub(_consume_bracket, working)
    spaced = _normalize_separators(working)

    # Remove parenthesized metadata like "(1080p)" while keeping meaningful titles/years
    def _consume_meta_paren(match: re.Match[str]) -> str:
        inner = match.group(1).strip()
        if re.fullmatch(r"(?:19|20)\d{2}", inner):
            return match.group(0)
        found = _extract_badges(inner)
        if found:
            badge_items.extend(found)
            return " "
        return match.group(0)

    spaced = re.sub(r"\(([^()]+)\)", _consume_meta_paren, spaced)
    spaced = _SPACE_RE.sub(" ", spaced).strip()

    # Detect TV episode markers: S06E01 / S06E01E02 / S06E01-E02 / 6x01
    ep_match = _SXXEXX_RE.search(spaced)
    if ep_match is None:
        ep_match = _NXNN_RE.search(spaced)

    show_title = ""
    episode_code = ""
    episode_title = ""
    year_badge = ""

    if ep_match is not None:
        season = int(ep_match.group("season"))
        ep_start = int(ep_match.group("episode"))
        ep_end_raw = ep_match.groupdict().get("episode_end")
        if ep_end_raw:
            episode_code = f"S{season:02d}E{ep_start:02d}-E{int(ep_end_raw):02d}"
        else:
            episode_code = f"S{season:02d}E{ep_start:02d}"

        prefix = spaced[: ep_match.start()].strip()
        suffix = spaced[ep_match.end() :].strip()

        # Extract year from show prefix (parenthesized or trailing after show title)
        ym = _YEAR_PAREN_RE.search(prefix)
        if ym is not None:
            year_badge = ym.group("year")
            prefix = f"{prefix[:ym.start()]} {prefix[ym.end():]}"
        else:
            ym_tail = _YEAR_TRAIL_RE.search(prefix)
            if ym_tail is not None and prefix[: ym_tail.start()].strip():
                year_badge = ym_tail.group("year")
                prefix = prefix[: ym_tail.start()]

        # Extract metadata tags from suffix and trim release tail
        meta_match = _METADATA_START_RE.search(suffix)
        if meta_match is not None:
            tail = suffix[meta_match.start() :]
            badge_items.extend(_extract_badges(tail))
            suffix = suffix[: meta_match.start()]
        else:
            badge_items.extend(_extract_badges(suffix))

        # Handle case where metadata leaked into show prefix
        p_meta = _METADATA_START_RE.search(prefix)
        if p_meta is not None and prefix[: p_meta.start()].strip():
            badge_items.extend(_extract_badges(prefix[p_meta.start() :]))
            prefix = prefix[: p_meta.start()]

        show_title = _strip_edge_punctuation(prefix)
        episode_title = _strip_edge_punctuation(suffix)
    else:
        meta_match = _METADATA_START_RE.search(spaced)
        head = spaced
        if meta_match is not None:
            tail = spaced[meta_match.start() :]
            badge_items.extend(_extract_badges(tail))
            head = spaced[: meta_match.start()]

        ym = _YEAR_PAREN_RE.search(head)
        if ym is not None and f"{head[:ym.start()]}{head[ym.end():]}".strip():
            year_badge = ym.group("year")
            head = f"{head[:ym.start()]} {head[ym.end():]}"
        else:
            ym_tail = _YEAR_TRAIL_RE.search(head)
            if ym_tail is not None and head[: ym_tail.start()].strip():
                year_badge = ym_tail.group("year")
                head = head[: ym_tail.start()]

        show_title = _strip_edge_punctuation(head)

    if year_badge:
        badge_items.append((5, year_badge))

    # Deduplicate badges while preserving canonical priority order
    ordered_badges: list[str] = []
    seen_labels: set[str] = set()
    for _order, label in sorted(badge_items, key=lambda item: item[0]):
        key = label.casefold()
        if key not in seen_labels:
            seen_labels.add(key)
            ordered_badges.append(label)

    # Assemble clean display title
    if episode_code:
        if show_title and episode_title:
            display = f"{show_title} · {episode_code} — {episode_title}"
        elif show_title:
            display = f"{show_title} · {episode_code}"
        elif episode_title:
            display = f"{episode_code} — {episode_title}"
        else:
            display = episode_code
    else:
        display = show_title

    if not display:
        display = _normalize_separators(stem) or stem

    return FormattedMediaTitle(
        display_title=display,
        show_title=show_title,
        episode_code=episode_code,
        episode_title=episode_title,
        badges=tuple(ordered_badges),
        raw_filename=raw_name,
    )


def format_display_filename(filename_or_path: str | Path) -> str:
    """Return just the cleaned display title for a video filename or path."""
    return format_media_filename(filename_or_path).display_title


def filter_display_badges(
    parsed_badges: tuple[str, ...],
    db_resolution_badge: str = "",
    *,
    max_count: int = 4,
) -> tuple[str, ...]:
    """Drop resolution badges already represented by the DB-probed badge and cap count."""
    db_res_norm = _RES_EQUIV.get(db_resolution_badge.strip().casefold(), db_resolution_badge.strip().casefold())
    filtered: list[str] = []
    for badge in parsed_badges:
        norm = _RES_EQUIV.get(badge.casefold(), badge.casefold())
        if db_res_norm and norm == db_res_norm:
            continue
        filtered.append(badge)
        if len(filtered) >= max_count:
            break
    return tuple(filtered)


@dataclass(slots=True)
class RootFolderRecord:
    id: int
    path: str
    added_at: int


@dataclass(slots=True)
class FolderRecord:
    id: int
    path: str
    name: str
    is_hidden: bool = False
    last_played_video_id: int | None = None
    last_played_at: int | None = None
    # Aggregated fields populated by queries
    video_count: int = 0
    watched_count: int = 0
    total_duration_ms: int = 0
    total_size: int = 0
    latest_added_at: int = 0
    preview_thumb_path: str | None = None
    last_played_video_name: str | None = None
    last_played_position_ms: int = 0
    last_played_duration_ms: int = 0
    last_played_is_watched: bool = False


@dataclass(slots=True)
class VideoRecord:
    id: int
    folder_id: int
    path: str
    filename: str
    duration_ms: int = 0
    file_size: int = 0
    width: int = 0
    height: int = 0
    added_at: int = 0
    last_position_ms: int = 0
    is_watched: bool = False
    last_played_at: int | None = None
    audio_delay_ms: int = 0
    sub_delay_ms: int = 0
    thumb_path: str | None = None
    # Joined metadata for Continue Watching / convenience
    folder_name: str = ""
    folder_path: str = ""

    @property
    def progress_ratio(self) -> float:
        if self.duration_ms <= 0:
            return 0.0
        if self.is_watched:
            return 1.0
        return max(0.0, min(1.0, self.last_position_ms / self.duration_ms))

    @property
    def is_new(self) -> bool:
        return not self.is_watched and self.last_position_ms <= 0

    @property
    def can_resume(self) -> bool:
        return not self.is_watched and self.last_position_ms > 0

    @property
    def resolution_pixels(self) -> int:
        return self.width * self.height


def normalize_fs_path(path: str | Path) -> str:
    """Return a canonical normalized filesystem path string."""
    return str(Path(path).resolve())


def format_duration_ms(ms: int | None) -> str:
    """Format milliseconds as H:MM:SS or MM:SS."""
    if not ms or ms <= 0:
        return "00:00"
    total_sec = int(ms // 1000)
    hours, rem = divmod(total_sec, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def format_total_duration_ms(ms: int | None) -> str:
    """Format aggregate folder duration concisely (e.g. '4h 18m', '23m', '45s')."""
    if not ms or ms <= 0:
        return "0m"
    total_sec = int(ms // 1000)
    hours, rem = divmod(total_sec, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}h {minutes}m"
    if minutes > 0:
        return f"{minutes}m"
    return f"{secs}s"


def format_file_size(size_bytes: int | None) -> str:
    """Format byte count into human-readable MB/GB string."""
    if not size_bytes or size_bytes <= 0:
        return "—"
    value = float(size_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024.0 or unit == "TB":
            if unit in ("B", "KB"):
                return f"{int(value)} {unit}"
            return f"{value:.1f} {unit}"
        value /= 1024.0
    return f"{value:.1f} TB"


def format_resolution_badge(width: int, height: int) -> str:
    """Map dimensions to a compact badge label (4K, 1440p, 1080p, 720p, SD)."""
    if width <= 0 or height <= 0:
        return ""
    max_dim = max(width, height)
    min_dim = min(width, height)
    if max_dim >= 3800 or min_dim >= 2000:
        return "4K"
    if max_dim >= 2500 or min_dim >= 1400:
        return "1440p"
    if max_dim >= 1900 or min_dim >= 1000:
        return "1080p"
    if max_dim >= 1200 or min_dim >= 700:
        return "720p"
    if min_dim >= 460:
        return "480p"
    return "SD"
