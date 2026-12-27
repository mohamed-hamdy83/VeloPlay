"""Data models and display formatting helpers for the media library."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re

from src.config import SUBTITLE_EXTENSIONS, VIDEO_EXTENSIONS

WATCHED_THRESHOLD = 0.90
CONTINUE_WATCHING_GROUP_BY_FOLDER_KEY = "continue_watching_group_by_folder"
SKIP_INTRO_SECONDS_SETTING_KEY = "skip_intro_seconds"
DEFAULT_SKIP_INTRO_SECONDS = 85
REMEMBER_FOLDER_PREFS_SETTING_KEY = "remember_folder_playback_prefs"

_KNOWN_MEDIA_EXTS = VIDEO_EXTENSIONS | SUBTITLE_EXTENSIONS
_SPACE_RE = re.compile(r"\s+")
_CRC32_TAG_RE = re.compile(r"\[[0-9A-Fa-f]{8}\]")
_SITE_GROUP_BRACKET_RE = re.compile(
    r"\b(?:yts|yify|rarbg|etrg|psa|qxr|tigole|amzn|nf|dsnp|hmax|atvp|gg|bz|mx|ag|lt)\b",
    re.IGNORECASE,
)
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
_SEASON_RANGE_RE = re.compile(
    r"(?:^|[\s._\-\[\(])(?:Seasons?\s+)?S(?P<s_start>\d{1,2})\s*(?:[\-–—]|to)\s*S?(?P<s_end>\d{1,2})(?=$|[\s._\-\]\)])"
    r"|(?:^|[\s._\-\[\(])Seasons?\s+(?P<ws_start>\d{1,2})\s*(?:[\-–—]|to)\s*(?P<ws_end>\d{1,2})(?=$|[\s._\-\]\)])",
    re.IGNORECASE,
)
_SEASON_WORD_RE = re.compile(
    r"(?:^|[\s._\-\[\(])(?:Complete\s+)?Season\s+(?P<season>\d{1,2})(?=$|[\s._\-\]\)])",
    re.IGNORECASE,
)
_SEASON_CODE_RE = re.compile(
    r"(?:^|[\s._\-\[\(])S(?P<season>\d{1,2})(?![Ee]\d)(?=$|[\s._\-\]\)])",
    re.IGNORECASE,
)
_FOLDER_NOISE_SUFFIX_RE = re.compile(
    r"^(?:complete(?:\s+series|\s+season)?|full\s+season|ita|eng|esp|spa|fre|fra|ger|deu|jpn|kor|chi|"
    r"rus|por|multi|dual|sub|dub|remastered|uncut|directors?\s+cut|special\s+edition|"
    r"[\s\-–—/,&+])+$",
    re.IGNORECASE,
)
_YEAR_PAREN_RE = re.compile(r"\(\s*(?P<year>(?:19|20)\d{2})\s*\)")
_YEAR_TRAIL_RE = re.compile(r"(?<=\S)\s+(?P<year>(?:19|20)\d{2})(?=$|\s+[\-–—]|\s*\(|\s*\[|\s)")
_PROTECTED_TOKEN_PATTERNS: tuple[tuple[re.Pattern[str], str, str], ...] = (
    (re.compile(r"\bH\.264\b", re.IGNORECASE), "H\x00264", "H.264"),
    (re.compile(r"\bH\.265\b", re.IGNORECASE), "H\x00265", "H.265"),
    (re.compile(r"\bx\.264\b", re.IGNORECASE), "x\x00264", "x.264"),
    (re.compile(r"\bx\.265\b", re.IGNORECASE), "x\x00265", "x.265"),
    (re.compile(r"\bDDP5\.1\b", re.IGNORECASE), "DDP5\x001", "DDP5.1"),
    (re.compile(r"\bDD\+5\.1\b", re.IGNORECASE), "DD+5\x001", "DD+5.1"),
    (re.compile(r"\bDD5\.1\b", re.IGNORECASE), "DD5\x001", "DD5.1"),
    (re.compile(r"(?<![\w])7\.1(?![\d])"), "7\x001", "7.1"),
    (re.compile(r"(?<![\w])5\.1(?![\d])"), "5\x001", "5.1"),
    (re.compile(r"(?<![\w])2\.0(?![\d])"), "2\x000", "2.0"),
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
    (re.compile(r"\bweb\b", re.IGNORECASE), "WEB", 31),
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
    (re.compile(r"(?<![\w])7\.1(?![\d])"), "7.1", 52),
    (re.compile(r"(?<![\w])5\.1(?![\d])"), "5.1", 52),
    (re.compile(r"(?<![\w])2\.0(?![\d])"), "2.0", 52),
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


@dataclass(frozen=True, slots=True)
class FormattedFolderTitle:
    """Non-destructive display representation parsed from a raw folder name."""

    display_title: str
    base_title: str = ""
    season_label: str = ""
    season_number: int | None = None
    badges: tuple[str, ...] = ()
    raw_name: str = ""


def _strip_media_extension(name: str) -> str:
    p = Path(name)
    if p.suffix.lower() in _KNOWN_MEDIA_EXTS:
        return p.stem
    return name


def _normalize_separators(text: str) -> str:
    out = text
    for pattern, sentinel, _canonical in _PROTECTED_TOKEN_PATTERNS:
        out = pattern.sub(sentinel, out)
    out = out.replace(".", " ").replace("_", " ")
    for _pattern, sentinel, canonical in _PROTECTED_TOKEN_PATTERNS:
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
        if label == "WEB" and ("WEB-DL" in seen or "WEBRip" in seen):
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
        if _SITE_GROUP_BRACKET_RE.search(inner):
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


def format_folder_name(folder_name_or_path: str | Path) -> FormattedFolderTitle:
    """Format a library folder name cleanly for UI display without modifying disk paths.

    Examples:
        'Peaky.Blinders.S06.1080p.ITA-ENG.BluRay.x265-V3SP4EV3R'
            -> display_title='Peaky Blinders · Season 6',
               badges=('1080p', 'BluRay', 'x265')
        'Breaking.Bad.Season.01.720p.WEB-DL.x264-GROUP'
            -> display_title='Breaking Bad · Season 1',
               badges=('720p', 'WEB-DL', 'x264')
    """
    raw_str = str(folder_name_or_path).strip()
    if not raw_str:
        return FormattedFolderTitle(display_title="", raw_name="")
    raw_name = Path(raw_str).name or raw_str

    badge_items: list[tuple[int, str]] = []
    working = _CRC32_TAG_RE.sub(" ", raw_name)

    def _consume_bracket(match: re.Match[str]) -> str:
        inner = _normalize_separators(match.group(1))
        found = _extract_badges(inner)
        if found:
            badge_items.extend(found)
            return " "
        if _SITE_GROUP_BRACKET_RE.search(inner):
            return " "
        return match.group(0)

    if _LEADING_GROUP_RE.match(working):
        without_lead = _LEADING_GROUP_RE.sub("", working, count=1)
        if without_lead.strip():
            lead_match = _LEADING_GROUP_RE.match(working)
            if lead_match is not None:
                badge_items.extend(_extract_badges(_normalize_separators(lead_match.group(0))))
            working = without_lead

    working = _BRACKET_RE.sub(_consume_bracket, working)
    spaced = _normalize_separators(working)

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

    # Check single-episode folder names (e.g. 'Show.S01E02.1080p.WEB-DL')
    ep_match = _SXXEXX_RE.search(spaced) or _NXNN_RE.search(spaced)
    if ep_match is not None:
        ep_fmt = format_media_filename(raw_name)
        season_num = int(ep_match.group("season"))
        return FormattedFolderTitle(
            display_title=ep_fmt.display_title,
            base_title=ep_fmt.show_title,
            season_label=ep_fmt.episode_code,
            season_number=season_num,
            badges=ep_fmt.badges,
            raw_name=raw_name,
        )

    base_title = ""
    season_label = ""
    season_number: int | None = None
    year_badge = ""
    extra_suffix = ""

    # Detect season range (S01-S05 / Seasons 1-5), word (Season 6), or code (S06)
    range_match = _SEASON_RANGE_RE.search(spaced)
    word_match = None if range_match is not None else _SEASON_WORD_RE.search(spaced)
    code_match = None if (range_match is not None or word_match is not None) else _SEASON_CODE_RE.search(spaced)
    season_match = range_match or word_match or code_match

    if season_match is not None:
        if range_match is not None:
            g = range_match.groupdict()
            s1 = int(g["s_start"] or g["ws_start"])
            s2 = int(g["s_end"] or g["ws_end"])
            season_label = f"Seasons {s1}–{s2}" if s1 != s2 else f"Season {s1}"
            season_number = s1
        else:
            s_num = int(season_match.group("season"))
            season_label = f"Season {s_num}"
            season_number = s_num

        prefix = spaced[: season_match.start()].strip()
        suffix = spaced[season_match.end() :].strip()

        # Trim trailing 'Complete' left before 'Season 6'
        prefix = re.sub(r"(?:^|\s)complete$", "", prefix, flags=re.IGNORECASE).strip()

        ym = _YEAR_PAREN_RE.search(prefix)
        if ym is not None:
            year_badge = ym.group("year")
            prefix = f"{prefix[:ym.start()]} {prefix[ym.end():]}"
        else:
            ym_tail = _YEAR_TRAIL_RE.search(prefix)
            if ym_tail is not None and prefix[: ym_tail.start()].strip():
                year_badge = ym_tail.group("year")
                prefix = prefix[: ym_tail.start()]

        p_meta = _METADATA_START_RE.search(prefix)
        if p_meta is not None and prefix[: p_meta.start()].strip():
            badge_items.extend(_extract_badges(prefix[p_meta.start() :]))
            prefix = prefix[: p_meta.start()]

        meta_match = _METADATA_START_RE.search(suffix)
        if meta_match is not None:
            badge_items.extend(_extract_badges(suffix[meta_match.start() :]))
            suffix = suffix[: meta_match.start()]
        else:
            badge_items.extend(_extract_badges(suffix))

        base_title = _strip_edge_punctuation(prefix)
        cleaned_suffix = _strip_edge_punctuation(suffix)
        if cleaned_suffix and not _FOLDER_NOISE_SUFFIX_RE.fullmatch(cleaned_suffix):
            extra_suffix = cleaned_suffix
    else:
        meta_match = _METADATA_START_RE.search(spaced)
        head = spaced
        if meta_match is not None:
            badge_items.extend(_extract_badges(spaced[meta_match.start() :]))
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

        base_title = _strip_edge_punctuation(head)

    if year_badge:
        badge_items.append((5, year_badge))

    ordered_badges: list[str] = []
    seen_labels: set[str] = set()
    for _order, label in sorted(badge_items, key=lambda item: item[0]):
        key = label.casefold()
        if key not in seen_labels:
            seen_labels.add(key)
            ordered_badges.append(label)

    if season_label:
        if base_title and extra_suffix:
            display = f"{base_title} · {season_label} — {extra_suffix}"
        elif base_title:
            display = f"{base_title} · {season_label}"
        elif extra_suffix:
            display = f"{season_label} — {extra_suffix}"
        else:
            display = season_label
    else:
        display = base_title

    if not display:
        display = _normalize_separators(raw_name) or raw_name

    return FormattedFolderTitle(
        display_title=display,
        base_title=base_title,
        season_label=season_label,
        season_number=season_number,
        badges=tuple(ordered_badges),
        raw_name=raw_name,
    )


def format_display_folder_name(folder_name_or_path: str | Path) -> str:
    """Return just the cleaned display title for a folder name or path."""
    return format_folder_name(folder_name_or_path).display_title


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
class BookmarkRecord:
    id: int
    video_id: int
    position_ms: int
    label: str = ""
    created_at: int = 0


@dataclass(slots=True)
class FolderRecord:
    id: int
    path: str
    name: str
    is_hidden: bool = False
    is_pinned: bool = False
    last_played_video_id: int | None = None
    last_played_at: int | None = None
    pref_audio_lang: str | None = None
    pref_sub_lang: str | None = None
    pref_speed: float | None = None
    skip_seconds: int | None = None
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
class FolderWatchStat:
    folder_id: int
    folder_name: str
    folder_path: str
    video_count: int
    watched_count: int
    watched_ms: int
    total_duration_ms: int
    is_pinned: bool = False


@dataclass(slots=True)
class LibraryStats:
    total_watched_ms: int = 0
    completed_videos: int = 0
    total_videos: int = 0
    active_folders: int = 0
    total_folders: int = 0
    in_progress_videos: int = 0
    total_duration_ms: int = 0
    top_folders: list[FolderWatchStat] = field(default_factory=list)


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
    intro_start_ms: int | None = None
    intro_end_ms: int | None = None
    intro_source: str = "none"
    intro_scan_status: str = ""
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


def format_hours_watched(ms: int | None) -> str:
    """Format cumulative watched milliseconds as decimal hours (e.g. '12.4 hrs')."""
    if not ms or ms <= 0:
        return "0.0 hrs"
    hours = ms / 3_600_000.0
    return f"{hours:.1f} hrs"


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
